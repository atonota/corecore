"""Check the leave endpoints' transport and record permission boundaries."""

import json
import time
from copy import deepcopy
from inspect import signature
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, today
from platform_core.version_check import VersionConflictError

from hrms_tr import leave, retention
from hrms_tr.api import approve_leave, cancel_leave, get_home_summary, get_leave_approver, reject_leave

# Employee fields that hold the person's name. Other record types copy them through a Link to Employee.
EMPLOYEE_NAME_FIELDS = frozenset(("employee_name", "first_name", "middle_name", "last_name"))
# Record types that the PO left outside the name cleanup, with the reason (O-80). None is approved yet.
NAME_COPY_EXCEPTIONS: dict[str, str] = {}


def raise_permission_error(message, exc=frappe.PermissionError, **kwargs):
	raise exc(message)


class ApprovalEndpointTest(TestCase):
	def test_get_leave_approver_has_typed_response(self):
		self.assertEqual(signature(get_leave_approver).return_annotation, dict[str, str | None])

	def test_approve_leave_guest_denied(self):
		self.assert_guest_denied(approve_leave)

	def test_cancel_leave_guest_denied(self):
		self.assert_guest_denied(cancel_leave)

	def test_get_leave_approver_guest_denied(self):
		self.assert_guest_denied(get_leave_approver)

	def test_reject_leave_guest_denied(self):
		self.assert_guest_denied(reject_leave)

	def test_get_home_summary_guest_denied(self):
		self.assert_guest_denied(get_home_summary)

	def test_get_home_summary_foreign_data_denied(self):
		"""Every part reads through the permission-checked list. Employee rows need employee read."""
		from hrms_tr import home_summary

		with (
			patch.object(home_summary, "frappe") as fake,
			patch.object(home_summary, "today", return_value="2026-11-26"),
		):
			fake.session.user = "manager@example.test"
			fake.get_list.return_value = []
			fake.has_permission.return_value = False
			summary = get_home_summary()
		self.assertEqual(summary["pending_approvals"], [])
		self.assertEqual(summary["problems"], [])
		self.assertEqual(summary["recent_changes"], [])
		fake.get_all.assert_not_called()
		fake.db.sql.assert_not_called()
		fake.has_permission.assert_called_once_with("Employee", "read")
		for call in fake.get_list.call_args_list:
			self.assertEqual(call.args[0], "Leave Application")
			self.assertNotIn("ignore_permissions", call.kwargs)
		pending = fake.get_list.call_args_list[0]
		self.assertEqual(pending.kwargs["filters"]["leave_approver"], "manager@example.test")

	def test_reject_leave_foreign_data_denied(self):
		doc = Mock()
		doc.check_permission.side_effect = frappe.PermissionError("Foreign application")
		with patch.object(leave, "frappe") as fake:
			fake.get_roles.return_value = ["HRT Manager"]
			fake.get_doc.return_value = doc
			with self.assertRaises(frappe.PermissionError):
				reject_leave("LEAVE-FOREIGN-0001", "2026-11-22 12:00:00")
		fake.get_doc.assert_called_once_with("Leave Application", "LEAVE-FOREIGN-0001", for_update=True)
		doc.check_permission.assert_called_once_with("read")
		doc.submit.assert_not_called()

	def test_reject_leave_without_approver_role_is_denied(self):
		with (
			patch.object(leave, "frappe") as fake,
			patch.object(leave, "_", side_effect=lambda message, context=None: message),
		):
			fake.get_roles.return_value = ["HRT Employee"]
			fake.PermissionError = frappe.PermissionError
			fake.throw.side_effect = raise_permission_error
			with self.assertRaises(frappe.PermissionError):
				reject_leave("LEAVE-0001", "2026-11-22 12:00:00")
		fake.get_doc.assert_not_called()

	def test_reject_leave_stale_version_is_rejected_under_lock(self):
		doc = Mock(employee="EMP-0001", docstatus=0, status="Open", modified="2026-11-22 12:00:01")
		with (
			patch.object(leave, "frappe") as fake,
			patch.object(leave, "_", side_effect=lambda message, context=None: message),
		):
			fake.get_roles.return_value = ["HRT Manager"]
			fake.session.user = "manager@example.test"
			fake.db.get_value.return_value = "employee@example.test"
			fake.get_doc.return_value = doc
			fake.TimestampMismatchError = frappe.TimestampMismatchError
			fake.throw.side_effect = raise_permission_error
			with self.assertRaises(VersionConflictError) as error:
				reject_leave("LEAVE-STALE-0001", "2026-11-22 12:00:00")
		self.assertEqual(error.exception.http_status_code, 409)
		fake.get_doc.assert_called_once_with("Leave Application", "LEAVE-STALE-0001", for_update=True)
		for operation in ("read", "write", "submit"):
			doc.check_permission.assert_any_call(operation)
		doc.submit.assert_not_called()
		self.assertEqual(doc.status, "Open")

	def test_reject_leave_sets_rejected_and_submits(self):
		doc = Mock(employee="EMP-0001", docstatus=0, status="Open", modified="2026-11-22 12:00:00")
		doc.name = "LEAVE-0001"
		with patch.object(leave, "frappe") as fake:
			fake.get_roles.return_value = ["HRT Manager"]
			fake.session.user = "manager@example.test"
			fake.db.get_value.return_value = "employee@example.test"
			fake.get_doc.return_value = doc
			self.assertEqual(reject_leave("LEAVE-0001", "2026-11-22 12:00:00"), {"name": "LEAVE-0001"})
		self.assertEqual(doc.status, "Rejected")
		doc.submit.assert_called_once_with()

	def test_reject_leave_missing_version_raises_validation_error(self):
		from hrms_tr import api

		with (
			patch.object(api, "_", side_effect=lambda message, context=None: message),
			patch.object(frappe, "throw", side_effect=raise_permission_error),
			patch.object(leave, "reject") as reject,
		):
			with self.assertRaises(frappe.ValidationError):
				reject_leave("LEAVE-MISSING")
		reject.assert_not_called()

	def test_reject_leave_throttles_by_authenticated_user(self):
		from types import SimpleNamespace

		cache = Mock()
		cache.make_key.return_value = b"site:counter"
		cache.get.return_value = 60
		cache.incrby.return_value = 61
		with (
			patch.object(frappe, "request", SimpleNamespace(method="POST")),
			patch.object(frappe, "session", frappe._dict(user="manager@example.test")),
			patch.object(frappe, "cache", cache),
			patch.object(frappe, "throw", side_effect=raise_permission_error),
			patch("frappe.rate_limiter._", side_effect=lambda text: text),
			patch.object(leave, "reject") as reject,
		):
			with self.assertRaises(frappe.RateLimitExceededError):
				reject_leave("HR-LAP-TEST", "2026-11-22 12:00:00")
		cache.make_key.assert_called_once_with("rl:hrms_tr.api.reject_leave:manager@example.test")
		reject.assert_not_called()

	def test_endpoint_methods(self):
		from hrms_tr import api

		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[api.reject_leave], ["POST"])
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[api.get_home_summary], ["GET"])

	def assert_guest_denied(self, endpoint):
		with (
			patch.object(frappe, "session", {"user": "Guest"}),
			patch.object(frappe, "response", {}),
			patch.object(frappe, "_", side_effect=lambda message: message),
			patch.object(frappe, "throw", side_effect=raise_permission_error),
		):
			with self.assertRaises(frappe.PermissionError):
				frappe.is_whitelisted(endpoint)

	def test_cancel_leave_foreign_data_denied(self):
		doc = Mock()
		doc.check_permission.side_effect = frappe.PermissionError("Foreign application")
		with patch.object(leave, "frappe") as fake:
			fake.get_roles.return_value = ["HRT Admin"]
			fake.get_doc.return_value = doc
			with self.assertRaises(frappe.PermissionError):
				cancel_leave("LEAVE-FOREIGN-0001", "2026-11-22 12:00:00")
		fake.get_doc.assert_called_once_with("Leave Application", "LEAVE-FOREIGN-0001", for_update=True)
		doc.check_permission.assert_called_once_with("read")
		doc.cancel.assert_not_called()

	def test_get_leave_approver_foreign_data_denied(self):
		native_module, method_name = leave.HRMS_APPROVER_METHOD.rsplit(".", 1)
		native_lookup = getattr(frappe.get_module(native_module), method_name)
		with (
			patch.object(leave, "frappe") as fake,
			patch(f"{native_module}.validate_leave_access", side_effect=frappe.PermissionError) as validate,
			patch(f"{native_module}.get_employee_leave_approver") as lookup,
		):
			fake.get_roles.return_value = ["HRT Employee"]
			fake.db.exists.return_value = True
			fake.get_attr.return_value = native_lookup
			with self.assertRaises(frappe.PermissionError):
				get_leave_approver("EMP-FOREIGN-0001")
		fake.get_attr.assert_called_once_with(leave.HRMS_APPROVER_METHOD)
		validate.assert_called_once_with("EMP-FOREIGN-0001", None)
		lookup.assert_not_called()

	def test_approve_leave_foreign_data_denied(self):
		doc = Mock()
		doc.check_permission.side_effect = frappe.PermissionError("Foreign application")
		with patch.object(leave, "frappe") as fake:
			fake.get_roles.return_value = ["HRT Manager"]
			fake.get_doc.return_value = doc
			with self.assertRaises(frappe.PermissionError):
				approve_leave("LEAVE-FOREIGN-0001", "2026-11-22 12:00:00")
		doc.check_permission.assert_called_once_with("read")
		doc.submit.assert_not_called()

	def test_approve_leave_stale_version_is_rejected_under_lock(self):
		doc = Mock(employee="EMP-0001", docstatus=0, status="Open", modified="2026-11-22 12:00:01")
		with (
			patch.object(leave, "frappe") as fake,
			patch.object(leave, "_", side_effect=lambda message, context=None: message),
		):
			fake.get_roles.return_value = ["HRT Manager"]
			fake.session.user = "manager@example.test"
			fake.db.get_value.return_value = "employee@example.test"
			fake.get_doc.return_value = doc
			fake.TimestampMismatchError = frappe.TimestampMismatchError
			fake.throw.side_effect = raise_permission_error
			with self.assertRaises(VersionConflictError) as error:
				approve_leave("LEAVE-STALE-0001", "2026-11-22 12:00:00")
		self.assertEqual(error.exception.http_status_code, 409)
		fake.get_doc.assert_called_once_with("Leave Application", "LEAVE-STALE-0001", for_update=True)
		doc.submit.assert_not_called()
		self.assertEqual(doc.status, "Open")

	def test_approve_leave_throttles_by_authenticated_user(self):
		from types import SimpleNamespace

		cache = Mock()
		cache.make_key.return_value = b"site:counter"
		cache.get.return_value = 60
		cache.incrby.return_value = 61
		with (
			patch.object(frappe, "request", SimpleNamespace(method="POST")),
			patch.object(frappe, "session", frappe._dict(user="manager@example.test")),
			patch.object(frappe, "cache", cache),
			patch.object(frappe, "throw", side_effect=raise_permission_error),
			patch("frappe.rate_limiter._", side_effect=lambda text: text),
			patch.object(leave, "approve") as approve,
		):
			with self.assertRaises(frappe.RateLimitExceededError):
				approve_leave("HR-LAP-TEST", "2026-11-22 12:00:00")
		cache.make_key.assert_called_once_with("rl:hrms_tr.api.approve_leave:manager@example.test")
		approve.assert_not_called()

	def test_missing_version_raises_native_validation_error(self):
		from hrms_tr import api

		with (
			patch.object(frappe, "_", side_effect=lambda message: message),
			patch.object(api, "_", create=True, side_effect=lambda message, context=None: message),
			patch.object(frappe, "throw", side_effect=raise_permission_error),
			patch.object(leave, "approve") as approve,
		):
			with self.assertRaises(frappe.ValidationError):
				approve_leave("LEAVE-MISSING")
		approve.assert_not_called()


class RetentionIntegrationTest(IntegrationTestCase):
	def test_purge_only_deletes_expired_leave_and_keeps_employee_and_allocation(self):
		prefix = frappe.generate_hash(length=12)
		expired = add_days(today(), -31)
		employee = frappe.get_doc(
			doctype="Employee", name=f"{prefix}-employee", status="Left", relieving_date=expired
		)
		employee.db_insert()
		allocation = frappe.get_doc(
			doctype="Leave Allocation", name=f"{prefix}-allocation", employee=employee.name, docstatus=1
		)
		allocation.db_insert()

		def insert_leave(suffix, end, docstatus=0, amended_from=None):
			doc = frappe.get_doc(
				doctype="Leave Application",
				name=f"{prefix}-{suffix}",
				employee=employee.name,
				from_date=end,
				to_date=end,
				docstatus=docstatus,
				amended_from=amended_from,
			)
			doc.db_insert()
			return doc.name

		older = insert_leave("1-expired", expired, docstatus=2)
		other = insert_leave("2-expired", expired)
		submitted = insert_leave("submitted", expired, docstatus=1)
		recent = insert_leave("recent", today(), amended_from=older)
		with patch.dict(frappe.conf, {"hrms_tr_retention_days": 30}):
			preview = retention.purge(limit=1)
			self.assertEqual((preview["leaves"], preview["remaining"]), (1, 1))
			self.assertTrue(frappe.db.exists("Leave Application", older))
			frappe.db.savepoint("before_retention_link_check")
			with self.assertRaises(frappe.LinkExistsError):
				retention.purge(dry_run=False, limit=1)
			frappe.db.rollback(save_point="before_retention_link_check")
			self.assertTrue(frappe.db.exists("Leave Application", older))
			frappe.db.set_value("Leave Application", recent, "amended_from", None)

			purge_outcome = retention.purge(dry_run=False, limit=1)
			self.assertEqual((purge_outcome["leaves"], purge_outcome["remaining"]), (1, 1))
			self.assertFalse(frappe.db.exists("Leave Application", older))
			self.assertFalse(frappe.db.exists("Deleted Document", {"deleted_name": older}))
			self.assertTrue(frappe.db.exists("Employee", employee.name))
			self.assertTrue(frappe.db.exists("Leave Allocation", allocation.name))
			for name in (other, submitted, recent):
				self.assertTrue(frappe.db.exists("Leave Application", name))


class EmployeeAnonymizationTest(IntegrationTestCase):
	def test_account_deletion_redacts_employee_and_keeps_leave(self):
		suffix = frappe.generate_hash(length=12)
		user = f"retention-{suffix}@example.test"
		frappe.get_doc(
			doctype="User", email=user, first_name="Synthetic", last_name="Employee", send_welcome_email=0
		).insert()
		issuer = "http://identity.localhost:8660/realms/platform"
		frappe.get_doc(doctype="PLT Identity Link", issuer=issuer, subject=suffix, user=user).insert()
		redacted_fields = {
			"first_name": "Synthetic",
			"middle_name": "Example",
			"last_name": "Employee",
			"employee_name": "Synthetic Example Employee",
			"cell_number": "+90 200 000 00 00",
			"emergency_phone_number": "+90 200 000 00 00",
			"person_to_be_contacted": "Synthetic Emergency Contact",
			"relation": "Synthetic relation",
			"passport_number": "NOT-A-PASSPORT",
			"place_of_issue": "Synthetic issuing place",
			"iban": "NOT-AN-IBAN",
			"bank_name": "Synthetic Bank",
			"bank_ac_no": "NOT-A-BANK-ACCOUNT",
			"health_details": "Synthetic health note",
			"health_insurance_no": "NOT-AN-INSURANCE-NUMBER",
			"family_background": "Synthetic family note",
			"current_address": "Synthetic current address",
			"permanent_address": "Synthetic permanent address",
			"bio": "Synthetic biography",
		}
		email_fields = {
			"personal_email": f"personal-{suffix}@example.test",
			"prefered_email": f"personal-{suffix}@example.test",
			"company_email": f"company-{suffix}@example.test",
		}
		cleared_fields = {
			"date_of_birth": "1990-01-01",
			"date_of_issue": "2010-01-01",
			"valid_upto": "2020-01-01",
			"blood_group": "A+",
			"marital_status": "Single",
			"image": "/files/synthetic-employee-image.png",
		}
		personal_fields = {**redacted_fields, **email_fields, **cleared_fields}
		employee = frappe.get_doc(
			doctype="Employee",
			name=f"{suffix}-employee",
			user_id=user,
			status="Active",
			attendance_device_id=f"SYNTHETIC-DEVICE-{suffix}",
			**personal_fields,
		)
		employee.db_insert()
		historical = frappe.get_doc(
			doctype="Employee",
			name=f"{suffix}-historical",
			user_id=user,
			status="Left",
			attendance_device_id=f"SYNTHETIC-OLD-DEVICE-{suffix}",
			**personal_fields,
		)
		historical.db_insert()
		other_user = f"retention-other-{suffix}@example.test"
		frappe.get_doc(
			doctype="User", email=other_user, first_name="Other", last_name="Employee", send_welcome_email=0
		).insert()
		other = frappe.get_doc(
			doctype="Employee", name=f"{suffix}-other", user_id=other_user, **personal_fields
		)
		other.db_insert()
		application = frappe.get_doc(
			doctype="Leave Application",
			name=f"{suffix}-leave",
			employee=employee.name,
			employee_name=personal_fields["employee_name"],
			from_date=today(),
			to_date=today(),
		)
		application.db_insert()
		with patch.object(frappe, "sendmail") as sendmail:
			request = frappe.get_doc(
				doctype="Personal Data Download Request", user=user, user_name="Synthetic Employee"
			).insert()
		sendmail.assert_called_once()
		self.assertEqual(sendmail.call_args.kwargs["recipients"], user)
		files = frappe.get_all(
			"File",
			filters={"attached_to_doctype": request.doctype, "attached_to_name": request.name},
			pluck="name",
		)
		self.assertEqual(len(files), 1)
		export = frappe.get_doc("File", files[0])
		# The rollback removes the File row only. Remove the written file as well.
		self.addCleanup(Path(export.get_full_path()).unlink, missing_ok=True)
		self.assertEqual((export.owner, export.is_private), (user, 1))
		employees = {record["name"]: record for record in json.loads(export.get_content())["Employee"]}
		self.assertEqual(set(employees), {employee.name, historical.name})
		self.assertEqual(employees[employee.name]["personal_email"], email_fields["personal_email"])

		changes = {
			"changed": [["first_name", "Previous name", "Synthetic"], ["status", "Inactive", "Active"]]
		}
		version = frappe.get_doc(
			doctype="Version", ref_doctype="Employee", docname=employee.name, data=json.dumps(changes)
		).insert()
		deleted_account = self.delete_account(issuer, suffix)
		self.assertEqual(deleted_account["status"], "Anonymized")
		employee.reload()
		self.assertEqual(employee.user_id, deleted_account["user"])
		for field in redacted_fields:
			self.assertEqual(employee.get(field), "[REDACTED]", field)
		for field in email_fields:
			self.assertEqual(employee.get(field), deleted_account["user"], field)
		for field in cleared_fields:
			self.assertFalse(employee.get(field), field)
		self.assertFalse(employee.attendance_device_id)
		historical.reload()
		self.assertFalse(historical.attendance_device_id)
		self.assertEqual(historical.user_id, deleted_account["user"])
		self.assertEqual(historical.first_name, "[REDACTED]")
		other.reload()
		self.assertEqual(other.employee_name, personal_fields["employee_name"])
		self.assertEqual(other.personal_email, personal_fields["personal_email"])
		self.assertEqual(other.user_id, other_user)
		application.reload()
		self.assertEqual(application.employee, employee.name)
		self.assertEqual(application.employee_name, "[REDACTED]")
		self.assertEqual(employee.status, "Active")
		version.reload()
		self.assertEqual((version.ref_doctype, version.docname), ("Employee", employee.name))
		self.assertEqual(json.loads(version.data)["changed"], [["status", "Inactive", "Active"]])

	def delete_account(self, issuer, subject):
		delete_account = frappe.get_attr("platform_core.api.identity.anonymize_user")
		with (
			patch.dict(
				frappe.conf,
				{
					"keycloak_public_url": "http://identity.localhost:8660",
					"keycloak_realm": "platform",
					"kimlik_deletion_hmac_key": "synthetic-anonymization-test-key",
				},
			),
			patch.object(frappe.local, "identity_service_claims", {"azp": "identity-sync"}, create=True),
			# No `create=True`: on Frappe's proxy object it deletes form_dict on exit, and later tests fail.
			patch.object(frappe.local, "form_dict", frappe._dict(issuer=issuer, subject=subject)),
			# Keep the real two-stage write inside the integration test's rollback.
			patch.object(frappe.db, "commit"),
		):
			return delete_account(issuer=issuer, subject=subject)

	def make_account(self):
		subject = frappe.generate_hash(length=12)
		user = f"name-copy-{subject}@example.test"
		# Frappe stops user creation after 60 users in an hour. This class creates more test accounts.
		with patch.dict(frappe.conf, {"throttle_user_limit": 1000}):
			frappe.get_doc(doctype="User", email=user, first_name="Synthetic", send_welcome_email=0).insert()
		issuer = "http://identity.localhost:8660/realms/platform"
		frappe.get_doc(doctype="PLT Identity Link", issuer=issuer, subject=subject, user=user).insert()
		return issuer, subject, user

	def installed_name_copies(self):
		"""Name copies on the installed site, as `(doctype, link_field, field)`.

		A record type counts when it has a Link to Employee and a field that copies the employee name:
		a field fetched from a name field through that link, or a field called `employee_name`.
		"""
		link_rows = [
			*frappe.get_all(
				"DocField",
				filters={"fieldtype": "Link", "options": "Employee", "parenttype": "DocType"},
				fields=["parent"],
				limit=0,
			),
			*frappe.get_all(
				"Custom Field",
				filters={"fieldtype": "Link", "options": "Employee"},
				fields=["dt as parent"],
				limit=0,
			),
		]
		copies = set()
		for doctype in sorted({row.parent for row in link_rows} - {"Employee"}):
			meta = frappe.get_meta(doctype)
			if meta.issingle or meta.is_virtual:
				continue
			links = [
				df.fieldname for df in meta.fields if df.fieldtype == "Link" and df.options == "Employee"
			]
			for df in meta.fields:
				source, _dot, target = (df.fetch_from or "").partition(".")
				if source in links and target in EMPLOYEE_NAME_FIELDS:
					copies.add((doctype, source, df.fieldname))
				elif df.fieldname == "employee_name" and "employee" in links:
					copies.add((doctype, "employee", df.fieldname))
		return copies

	def hook_name_copies(self):
		return {
			(spec["doctype"], spec["link_field"], field)
			for ref in frappe.get_hooks("user_data_fields")
			if ref.get("doctype") == "Employee"
			for spec in ref.get("linked_name_copies") or ()
			for field in spec["fields"]
		}

	def test_hook_covers_every_installed_employee_name_copy(self):
		installed = self.installed_name_copies()
		self.assertIn(("Leave Ledger Entry", "employee", "employee_name"), installed)
		missing = sorted(
			f"{doctype}.{field} (link: {link_field})"
			for doctype, link_field, field in installed - self.hook_name_copies()
			if doctype not in NAME_COPY_EXCEPTIONS
		)
		self.assertEqual(
			missing, [], f"{len(missing)} employee name copies are missing from linked_name_copies"
		)

	def test_hook_name_copies_match_the_installed_schema(self):
		for doctype, link_field, field in sorted(self.hook_name_copies()):
			with self.subTest(doctype=doctype, link_field=link_field, field=field):
				self.assertTrue(frappe.db.exists("DocType", doctype))
				meta = frappe.get_meta(doctype)
				link = meta.get_field(link_field)
				self.assertIsNotNone(link)
				self.assertEqual((link.fieldtype, link.options), ("Link", "Employee"))
				self.assertIsNotNone(meta.get_field(field))
				self.assertNotIn(doctype, NAME_COPY_EXCEPTIONS)

	def make_leave_master_data(self, subject):
		"""A company with a holiday list and a leave type, enough for HRMS to approve a leave."""
		company = f"Name Copy Company {subject}"
		# Written directly: the company setup of ERPNext is not the subject of this test.
		doc = frappe.get_doc(
			doctype="Company",
			company_name=company,
			abbr=subject[:8],
			default_currency="TRY",
			country="Türkiye",
		)
		doc.name = company
		doc.db_insert()
		holiday_list = f"Name Copy Holidays {subject}"
		frappe.get_doc(
			doctype="Holiday List",
			holiday_list_name=holiday_list,
			from_date=add_days(today(), -30),
			to_date=add_days(today(), 30),
		).insert()
		# HRMS 16 finds the holiday list of an employee through a submitted assignment.
		assignment = frappe.get_doc(
			doctype="Holiday List Assignment",
			applicable_for="Company",
			assigned_to=company,
			holiday_list=holiday_list,
			from_date=add_days(today(), -30),
			docstatus=1,
		)
		assignment.name = f"HR-HLA-{subject}"
		assignment.db_insert()
		leave_type = f"Name Copy Leave {subject}"
		# Leave without pay: HRMS does not ask for an allocation.
		frappe.get_doc(doctype="Leave Type", leave_type_name=leave_type, is_lwp=1).insert()
		return company, leave_type

	def test_account_deletion_redacts_the_ledger_entry_of_an_approved_leave(self):
		issuer, subject, user = self.make_account()
		company, leave_type = self.make_leave_master_data(subject)
		ledgers = []
		for label, owner in (("current", user), ("namesake", None)):
			employee = frappe.get_doc(
				doctype="Employee",
				name=f"{subject}-{label}",
				user_id=owner,
				first_name="Synthetic",
				employee_name="Synthetic Example Employee",
				company=company,
				status="Active",
				date_of_joining=add_days(today(), -20),
			)
			employee.db_insert()
			application = frappe.get_doc(
				doctype="Leave Application",
				employee=employee.name,
				leave_type=leave_type,
				from_date=today(),
				to_date=today(),
				status="Open",
			)
			with (
				patch.object(application, "validate_leave_approver"),
				patch.object(application, "notify_employee"),
			):
				application.insert()
				application.status = "Approved"
				# HRMS writes the Leave Ledger Entry itself when the approved leave is submitted.
				application.submit()
			name = frappe.db.get_value(
				"Leave Ledger Entry",
				{"transaction_type": "Leave Application", "transaction_name": application.name},
			)
			self.assertTrue(name, "HRMS wrote no Leave Ledger Entry for the approved leave")
			ledger = frappe.get_doc("Leave Ledger Entry", name)
			self.assertEqual(ledger.employee_name, "Synthetic Example Employee")
			ledgers.append((owner, ledger, ledger.as_dict()))
		self.delete_account(issuer, subject)
		for owner, ledger, original in ledgers:
			ledger.reload()
			with self.subTest(owner=owner):
				self.assertEqual(
					ledger.employee_name, "[REDACTED]" if owner else "Synthetic Example Employee"
				)
				self.assertEqual(ledger.docstatus, 1)
				for field, expected_value in original.items():
					if field != "employee_name":
						self.assertEqual(ledger.get(field), expected_value, field)

	def test_account_deletion_redacts_child_table_name_copies_and_only_their_history(self):
		issuer, subject, user = self.make_account()
		parent = frappe.get_doc(doctype="Payroll Entry", name=f"{subject}-payroll", docstatus=1)
		parent.db_insert()
		rows = []
		for label, owner in (("current", user), ("namesake", None)):
			employee = frappe.get_doc(
				doctype="Employee", name=f"{subject}-{label}", user_id=owner, first_name="Synthetic"
			)
			employee.db_insert()
			row = parent.append(
				"employees",
				{
					"employee": employee.name,
					"employee_name": "Synthetic Example Employee",
					"designation": "Synthetic Designation",
				},
			)
			row.db_insert()
			row.reload()
			rows.append((owner, row, row.as_dict()))
		removed = {
			"name": "removed-row",
			"employee": rows[0][1].employee,
			"employee_name": "Synthetic Example Employee",
		}
		history = {
			"changed": [["status", "Draft", "Submitted"]],
			"added": [
				[
					"employees",
					{"name": row.name, "employee": row.employee, "employee_name": row.employee_name},
				]
				for _owner, row, _original in rows
			],
			"removed": [["employees", removed]],
			"row_changed": [
				[
					"employees",
					index,
					row.name,
					[["employee_name", "Old Synthetic", row.employee_name], ["idx", 1, 2]],
				]
				for index, (_owner, row, _original) in enumerate(rows)
			],
		}
		version = frappe.get_doc(
			doctype="Version",
			ref_doctype="Payroll Entry",
			docname=parent.name,
			owner="Administrator",
			data=json.dumps(history),
		)
		version.db_insert()
		self.delete_account(issuer, subject)
		for owner, row, original in rows:
			row.reload()
			with self.subTest(owner=owner):
				self.assertEqual(row.employee_name, "[REDACTED]" if owner else "Synthetic Example Employee")
				for field, expected_value in original.items():
					if field != "employee_name":
						self.assertEqual(row.get(field), expected_value, field)
		version.reload()
		cleaned = json.loads(version.data)
		current = rows[0][1]
		self.assertEqual(cleaned["changed"], history["changed"])
		self.assertEqual(cleaned["added"][0][1], {"name": current.name, "employee": current.employee})
		self.assertEqual(cleaned["added"][1], history["added"][1])
		self.assertEqual(cleaned["removed"][0][1], {"name": "removed-row", "employee": current.employee})
		self.assertEqual(
			cleaned["row_changed"],
			[["employees", 0, current.name, [["idx", 1, 2]]], history["row_changed"][1]],
		)

	def test_account_deletion_redacts_employee_child_table_text(self):
		issuer, subject, user = self.make_account()
		child_fields = {
			"education": ("school_univ", "qualification", "class_per", "maj_opt_subj"),
			"external_work_history": (
				"company_name",
				"designation",
				"address",
				"contact",
				"total_experience",
			),
		}
		rows = []
		for label, owner in (("current", user), ("historical", user), ("namesake", None)):
			employee = frappe.get_doc(
				doctype="Employee", name=f"{subject}-{label}", user_id=owner, first_name="Synthetic"
			)
			employee.db_insert()
			for table, fields in child_fields.items():
				values = dict.fromkeys(fields, "Synthetic Example Employee")
				values.update(
					{"level": "Graduate", "year_of_passing": 2000}
					if table == "education"
					else {"salary": 123}
				)
				child = employee.append(table, values)
				child.db_insert()
				rows.append((owner, child, fields))
		self.delete_account(issuer, subject)
		for owner, row, fields in rows:
			row.reload()
			for field in fields:
				with self.subTest(table=row.doctype, owner=owner, field=field):
					self.assertEqual(row.get(field), "[REDACTED]" if owner else "Synthetic Example Employee")

			if row.doctype == "Employee Education":
				self.assertEqual(row.level, None if owner else "Graduate")
				self.assertFalse(row.year_of_passing) if owner else self.assertEqual(
					row.year_of_passing, 2000
				)
			else:
				self.assertFalse(row.salary) if owner else self.assertEqual(row.salary, 123)

	def test_account_deletion_redacts_work_record_names_without_changing_business_data(self):
		issuer, subject, user = self.make_account()
		rows = []
		for label, owner in (("current", user), ("historical", user), ("namesake", None)):
			employee = frappe.get_doc(
				doctype="Employee", name=f"{subject}-{label}", user_id=owner, first_name="Synthetic"
			)
			employee.db_insert()
			for doctype in ("Leave Application", "Attendance", "Salary Slip"):
				for status in (0, 1, 2):
					row = frappe.get_doc(
						doctype=doctype,
						name=f"{subject}-{label}-{doctype}-{status}",
						employee=employee.name,
						employee_name="Synthetic Example Employee",
						docstatus=status,
					)
					row.db_insert()
					row.reload()
					rows.append((owner, row, row.as_dict()))
		first_outcome = self.delete_account(issuer, subject)
		self.assertEqual(self.delete_account(issuer, subject), first_outcome)
		for owner, row, original in rows:
			row.reload()
			with self.subTest(doctype=row.doctype, owner=owner, status=row.docstatus):
				self.assertEqual(row.employee_name, "[REDACTED]" if owner else "Synthetic Example Employee")
				for field, expected_value in original.items():
					if field != "employee_name":
						self.assertEqual(row.get(field), expected_value, field)

	def test_account_deletion_cleans_child_and_work_record_history_from_other_authors(self):
		issuer, subject, user = self.make_account()
		employee = frappe.get_doc(
			doctype="Employee", name=f"{subject}-employee", user_id=user, first_name="Synthetic"
		)
		employee.db_insert()
		application = frappe.get_doc(
			doctype="Leave Application",
			name=f"{subject}-leave",
			employee=employee.name,
			employee_name="Synthetic Example Employee",
		)
		application.db_insert()
		child_history = {
			"changed": [["status", "Active", "Left"]],
			"added": [
				[
					"education",
					{"name": "old-row", "school_univ": "Synthetic Example Employee", "year_of_passing": 2000},
				]
			],
			"removed": [
				["external_work_history", {"company_name": "Synthetic Example Employee", "salary": 123}]
			],
			"row_changed": [
				[
					"education",
					0,
					"old-row",
					[
						["school_univ", "Old Synthetic", "Synthetic Example Employee"],
						["year_of_passing", 1999, 2000],
					],
				]
			],
		}
		work_history = {
			"changed": [
				["employee_name", "Old Synthetic", "Synthetic Example Employee"],
				["status", "Open", "Approved"],
			]
		}
		versions = []
		for doc, history in ((employee, child_history), (application, work_history)):
			version = frappe.get_doc(
				doctype="Version",
				ref_doctype=doc.doctype,
				docname=doc.name,
				owner="Administrator",
				data=json.dumps(history),
			)
			version.db_insert()
			versions.append(version)
		self.delete_account(issuer, subject)
		for version in versions:
			version.reload()
			self.assertNotIn("Synthetic", version.data)
		self.assertEqual(json.loads(versions[1].data)["changed"], [["status", "Open", "Approved"]])
		cleaned = json.loads(versions[0].data)
		self.assertEqual(cleaned["changed"], child_history["changed"])
		self.assertEqual(cleaned["added"][0][1], {"name": "old-row"})
		self.assertEqual(cleaned["removed"][0][1], {})
		self.assertEqual(cleaned["row_changed"], [])

	def test_account_deletion_keeps_rows_with_a_different_parent_binding(self):
		issuer, subject, user = self.make_account()
		employee = frappe.get_doc(
			doctype="Employee", name=f"{subject}-employee", user_id=user, first_name="Synthetic"
		)
		employee.db_insert()
		rows = []
		for parenttype, parentfield in (("Job Applicant", "education"), ("Employee", "unrelated_table")):
			row = frappe.get_doc(
				doctype="Employee Education",
				parent=employee.name,
				parenttype=parenttype,
				parentfield=parentfield,
				school_univ="Synthetic Other Employee",
			)
			row.db_insert()
			rows.append(row)
		self.delete_account(issuer, subject)
		for row in rows:
			row.reload()
			self.assertEqual(row.school_univ, "Synthetic Other Employee")

	def test_account_deletion_rejects_malformed_child_history(self):
		issuer, subject, user = self.make_account()
		employee = frappe.get_doc(
			doctype="Employee", name=f"{subject}-employee", user_id=user, first_name="Synthetic"
		)
		employee.db_insert()
		version = frappe.get_doc(
			doctype="Version",
			ref_doctype="Employee",
			docname=employee.name,
			owner="Administrator",
			data=json.dumps({"added": [["education", "Synthetic Name"]]}),
		)
		version.db_insert()
		with self.assertRaises(frappe.ValidationError):
			self.delete_account(issuer, subject)
		version.reload()
		self.assertEqual(json.loads(version.data), {"added": [["education", "Synthetic Name"]]})

	def test_account_deletion_keeps_internal_work_history(self):
		issuer, subject, user = self.make_account()
		employee = frappe.get_doc(
			doctype="Employee", name=f"{subject}-employee", user_id=user, first_name="Synthetic"
		)
		employee.db_insert()
		row = employee.append(
			"internal_work_history",
			{
				"branch": "Synthetic Branch",
				"department": "Synthetic Department",
				"designation": "Synthetic Designation",
				"from_date": "2000-01-01",
				"to_date": "2001-01-01",
			},
		)
		row.db_insert()
		row.reload()
		original = row.as_dict()
		self.delete_account(issuer, subject)
		row.reload()
		self.assertEqual(row.as_dict(), original)

	def test_account_deletion_cleans_link_titles_only_when_enabled(self):
		for show_title in (0, 1):
			with self.subTest(show_title=show_title):
				issuer, subject, user = self.make_account()
				employee = frappe.get_doc(
					doctype="Employee", name=f"{subject}-employee", user_id=user, first_name="Synthetic"
				)
				employee.db_insert()
				application = frappe.get_doc(
					doctype="Leave Application",
					name=f"{subject}-leave",
					employee=employee.name,
					employee_name="Synthetic Employee",
				)
				application.db_insert()
				change = (
					["employee", "Synthetic Old", "Synthetic Employee"]
					if show_title
					else ["employee", None, employee.name]
				)
				version = frappe.get_doc(
					doctype="Version",
					ref_doctype="Leave Application",
					docname=application.name,
					owner="Administrator",
					data=json.dumps({"changed": [change]}),
				)
				version.db_insert()
				with patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", show_title):
					self.delete_account(issuer, subject)
				version.reload()
				# The link change stays and loses the person's side. The earlier holder is another employee.
				cleaned = [["employee", "Synthetic Old", "[REDACTED]"]] if show_title else [change]
				self.assertEqual(json.loads(version.data)["changed"], cleaned)

	def test_account_deletion_skips_absent_hook_schema(self):
		issuer, subject, user = self.make_account()
		employee = frappe.get_doc(
			doctype="Employee", name=f"{subject}-employee", user_id=user, first_name="Synthetic"
		)
		employee.db_insert()
		get_hooks = frappe.get_hooks

		def optional_schema(hook=None, *args, **kwargs):
			hook_value = get_hooks(hook, *args, **kwargs)
			if hook != "user_data_fields":
				return hook_value
			hook_value = deepcopy(hook_value)
			for ref in hook_value:
				if ref.get("doctype") != "Employee":
					continue
				ref.setdefault("child_tables", {}).update(
					{
						"missing_table": ["missing_field"],
						"education": ["missing_field"],
					}
				)
				ref.setdefault("linked_name_copies", []).extend(
					[
						{
							"doctype": "Missing Synthetic Record",
							"link_field": "employee",
							"fields": ["employee_name"],
						},
						{
							"doctype": "Leave Application",
							"link_field": "employee",
							"fields": ["missing_field"],
						},
					]
				)
			return hook_value

		with patch.object(frappe, "get_hooks", side_effect=optional_schema):
			outcome = self.delete_account(issuer, subject)
		self.assertEqual(outcome["status"], "Anonymized")

	def test_account_deletion_keeps_other_employee_history_and_unselected_row_changes(self):
		issuer, subject, user = self.make_account()
		histories = []
		for label, owner in (("current", user), ("namesake", None)):
			employee = frappe.get_doc(
				doctype="Employee", name=f"{subject}-{label}", user_id=owner, first_name="Synthetic"
			)
			employee.db_insert()
			history = {
				"row_changed": [
					["education", 0, "old-row", [["school_univ", "Old", "Synthetic School"], ["idx", 1, 2]]]
				]
			}
			version = frappe.get_doc(
				doctype="Version",
				ref_doctype="Employee",
				docname=employee.name,
				owner="Administrator",
				data=json.dumps(history),
			)
			version.db_insert()
			histories.append((owner, version, history))
		self.delete_account(issuer, subject)
		for owner, version, history in histories:
			version.reload()
			expected = {"row_changed": [["education", 0, "old-row", [["idx", 1, 2]]]]} if owner else history
			self.assertEqual(json.loads(version.data), expected)

	def test_account_deletion_cleans_the_history_of_a_removed_child_row(self):
		# AJA-3150 finding 1: the parent has no current row of the person, only a removed one in history.
		issuer, subject, user = self.make_account()
		employee = frappe.get_doc(
			doctype="Employee", name=f"{subject}-employee", user_id=user, first_name="Synthetic"
		)
		employee.db_insert()
		parent = frappe.get_doc(doctype="Payroll Entry", name=f"{subject}-payroll", docstatus=1)
		parent.db_insert()
		history = {
			"added": [
				[
					"employees",
					{"name": "gone-row", "employee": employee.name, "employee_name": "Synthetic Gone"},
				]
			],
			"row_changed": [
				["employees", 0, "gone-row", [["employee_name", "Synthetic Old", "Synthetic Gone"]]]
			],
			"removed": [
				[
					"employees",
					{"name": "gone-row", "employee": employee.name, "employee_name": "Synthetic Gone"},
				]
			],
		}
		version = frappe.get_doc(
			doctype="Version",
			ref_doctype="Payroll Entry",
			docname=parent.name,
			owner="Administrator",
			data=json.dumps(history),
		)
		version.db_insert()
		self.delete_account(issuer, subject)
		version.reload()
		self.assertNotIn("Synthetic", version.data)
		cleaned = json.loads(version.data)
		self.assertEqual(cleaned["removed"][0][1], {"name": "gone-row", "employee": employee.name})
		self.assertEqual(cleaned["row_changed"], [])

	def test_account_deletion_cleans_the_history_of_a_record_moved_to_another_employee(self):
		# AJA-3150 finding 2: the record now links to another employee. Its history holds the person's name.
		issuer, subject, user = self.make_account()
		names = {}
		for label, owner in (("current", user), ("other", None)):
			employee = frappe.get_doc(
				doctype="Employee", name=f"{subject}-{label}", user_id=owner, first_name="Synthetic"
			)
			employee.db_insert()
			names[label] = employee.name
		application = frappe.get_doc(
			doctype="Leave Application",
			name=f"{subject}-leave",
			employee=names["other"],
			employee_name="Other Person",
		)
		application.db_insert()
		parent = frappe.get_doc(doctype="Payroll Entry", name=f"{subject}-payroll", docstatus=1)
		parent.db_insert()
		row = parent.append("employees", {"employee": names["other"], "employee_name": "Other Person"})
		row.db_insert()
		histories = (
			(
				application,
				{
					"changed": [
						["employee", names["current"], names["other"]],
						["employee_name", "Synthetic Moved", "Other Person"],
						["status", "Open", "Approved"],
					]
				},
			),
			(
				parent,
				{
					"added": [
						[
							"employees",
							{
								"name": row.name,
								"employee": names["current"],
								"employee_name": "Synthetic Moved",
							},
						]
					],
					"row_changed": [
						[
							"employees",
							0,
							row.name,
							[
								["employee", names["current"], names["other"]],
								["employee_name", "Synthetic Moved", "Other Person"],
							],
						]
					],
				},
			),
		)
		versions = []
		for doc, history in histories:
			version = frappe.get_doc(
				doctype="Version",
				ref_doctype=doc.doctype,
				docname=doc.name,
				owner="Administrator",
				data=json.dumps(history),
			)
			version.db_insert()
			versions.append(version)
		self.delete_account(issuer, subject)
		for version in versions:
			version.reload()
			self.assertNotIn("Synthetic", version.data)
		self.assertEqual(
			json.loads(versions[0].data)["changed"],
			[
				["employee", names["current"], names["other"]],
				# The other employee's side of the copied name stays (AJA-4982 review).
				["employee_name", "[REDACTED]", "Other Person"],
				["status", "Open", "Approved"],
			],
		)
		application.reload()
		row.reload()
		self.assertEqual((application.employee_name, row.employee_name), ("Other Person", "Other Person"))

	def insert_history(self, doc, changes, minute, ensure_ascii=True):
		version = frappe.get_doc(
			doctype="Version",
			ref_doctype=doc.doctype,
			docname=doc.name,
			owner="Administrator",
			creation=f"2026-01-01 10:{minute:02d}:00",
			data=json.dumps(
				changes if isinstance(changes, dict) else {"changed": changes}, ensure_ascii=ensure_ascii
			),
		)
		version.db_insert()
		return version

	def test_account_deletion_cleans_link_titles_of_a_record_moved_to_another_employee(self):
		# AJA-4982 finding 1: the link shows its title, so the history holds the person's name, not the record name.
		# The option can be off again at deletion time. The titles written earlier are still cleaned.
		for show_title in (1, 0):
			with self.subTest(show_title=show_title):
				issuer, subject, user = self.make_account()
				# Frappe stores the history as UTF-8 JSON. A quote in a Turkish name is escaped, the letters are not.
				moved, earlier = f'Synthetic "Taşınan" {subject}', f"Synthetic Earlier {subject}"  # noqa: RUF001 - Turkish text is tested on purpose
				current = frappe.get_doc(
					doctype="Employee",
					name=f"{subject}-current",
					user_id=user,
					first_name="Synthetic",
					employee_name=moved,
				)
				current.db_insert()
				other = frappe.get_doc(
					doctype="Employee",
					name=f"{subject}-other",
					first_name="Other",
					employee_name="Other Person",
				)
				other.db_insert()
				# The person's name changed once. A record that moved before the change holds the earlier name.
				self.insert_history(current, [["employee_name", earlier, moved]], 1)
				versions = []
				for label, title in (("early", earlier), ("late", moved)):
					application = frappe.get_doc(
						doctype="Leave Application",
						name=f"{subject}-{label}",
						employee=other.name,
						employee_name="Other Person",
					)
					application.db_insert()
					versions.append(
						self.insert_history(
							application,
							[
								["employee", title, "Other Person"],
								["employee_name", title, "Other Person"],
								["status", "Open", "Approved"],
							],
							2,
							ensure_ascii=False,
						)
					)
				with patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", show_title):
					self.delete_account(issuer, subject)
				for version in versions:
					version.reload()
					self.assertNotIn("Synthetic", version.data)
					self.assertEqual(
						json.loads(version.data)["changed"],
						[
							["employee", "[REDACTED]", "Other Person"],
							["employee_name", "[REDACTED]", "Other Person"],
							["status", "Open", "Approved"],
						],
					)

	def test_account_deletion_keeps_the_name_history_of_the_next_employee(self):
		# AJA-4982 finding 2: only the entries from the person's time on the record lose the copied name.
		issuer, subject, user = self.make_account()
		names = {}
		for label, owner in (("current", user), ("other", None)):
			employee = frappe.get_doc(
				doctype="Employee", name=f"{subject}-{label}", user_id=owner, first_name="Synthetic"
			)
			employee.db_insert()
			names[label] = employee.name
		moved_away = frappe.get_doc(
			doctype="Leave Application",
			name=f"{subject}-away",
			employee=names["other"],
			employee_name="Other Fixed",
		)
		moved_away.db_insert()
		moved_here = frappe.get_doc(
			doctype="Leave Application",
			name=f"{subject}-here",
			employee=names["current"],
			employee_name="Synthetic Back",
		)
		moved_here.db_insert()
		away_move = ["employee", names["current"], names["other"]]
		here_move = ["employee", names["other"], names["current"]]
		other_fix = ["employee_name", "Other Person", "Other Fixed"]
		cases = (
			(moved_away, [["employee_name", "Synthetic Old", "Synthetic Moved"]], 1, []),
			(
				moved_away,
				[away_move, ["employee_name", "Synthetic Moved", "Other Person"]],
				2,
				[away_move, ["employee_name", "[REDACTED]", "Other Person"]],
			),
			(
				moved_away,
				[other_fix, ["status", "Open", "Approved"]],
				3,
				[other_fix, ["status", "Open", "Approved"]],
			),
			(moved_here, [other_fix], 1, [other_fix]),
			(
				moved_here,
				[here_move, ["employee_name", "Other Fixed", "Synthetic Back"]],
				2,
				[here_move, ["employee_name", "Other Fixed", "[REDACTED]"]],
			),
			(moved_here, [["employee_name", "Synthetic Back", "Synthetic Last"]], 3, []),
		)
		versions = [
			(self.insert_history(doc, changes, minute), expected) for doc, changes, minute, expected in cases
		]
		self.delete_account(issuer, subject)
		for version, expected in versions:
			version.reload()
			self.assertEqual(json.loads(version.data)["changed"], expected)
			self.assertNotIn("Synthetic", version.data)

	def test_account_deletion_keeps_the_link_title_history_of_a_namesake(self):
		# AJA-4982 review: two employees share a title. A title in a history then names neither of them.
		# The namesake holds the title now, held it before a later name change, or has it as record name.
		# In the last case the person's own record name is the namesake's title.
		for case in ("title", "earlier title", "record name", "own record name"):
			with self.subTest(case=case):
				issuer, subject, user = self.make_account()
				# The title is unique to this case, so employees of the other cases are not namesakes.
				shared = f"Synthetic Same {subject}"
				for name, owner, title in (
					(
						shared if case == "own record name" else f"{subject}-current",
						user,
						"Synthetic Own" if case == "own record name" else shared,
					),
					(
						shared if case == "record name" else f"{subject}-namesake",
						None,
						shared if case in ("title", "own record name") else "Synthetic Renamed",
					),
					(f"{subject}-other", None, "Other Person"),
				):
					employee = frappe.get_doc(
						doctype="Employee",
						name=name,
						user_id=owner,
						first_name="Synthetic",
						employee_name=title,
					)
					employee.db_insert()
					if case == "earlier title" and owner is None and title != "Other Person":
						self.insert_history(employee, [["employee_name", shared, "Synthetic Renamed"]], 1)
				application = frappe.get_doc(
					doctype="Leave Application",
					name=f"{subject}-leave",
					employee=f"{subject}-other",
					employee_name="Other Person",
				)
				application.db_insert()
				changes = [["employee", shared, "Other Person"], ["employee_name", shared, "Other Person"]]
				version = self.insert_history(application, changes, 2)
				with patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", 1):
					self.delete_account(issuer, subject)
				version.reload()
				self.assertEqual(json.loads(version.data)["changed"], changes)

	def test_account_deletions_in_any_order_clean_a_record_that_moved_twice(self):
		# AJA-4982 review: the record went from the first person to the second, then to a third employee.
		# The second person is deleted first. The link history must still lead to the first person.
		accounts = [self.make_account(), self.make_account()]
		titles = [f"Synthetic First {accounts[0][1]}", f"Synthetic Second {accounts[1][1]}", "Other Third"]
		for (_issuer, subject, user), title in zip(accounts, titles, strict=False):
			frappe.get_doc(
				doctype="Employee",
				name=f"{subject}-employee",
				user_id=user,
				first_name="Synthetic",
				employee_name=title,
			).db_insert()
		subject = accounts[0][1]
		third = frappe.get_doc(
			doctype="Employee", name=f"{subject}-third", first_name="Other", employee_name=titles[2]
		)
		third.db_insert()
		parent = frappe.get_doc(doctype="Payroll Entry", name=f"{subject}-payroll", docstatus=1)
		parent.db_insert()
		row = parent.append("employees", {"employee": third.name, "employee_name": "Other Fixed"})
		row.db_insert()
		application = frappe.get_doc(
			doctype="Leave Application",
			name=f"{subject}-leave",
			employee=third.name,
			employee_name="Other Fixed",
		)
		application.db_insert()
		third_fix = ["employee_name", titles[2], "Other Fixed"]
		cases = (
			([["employee_name", "Synthetic Old", titles[0]]], []),
			(
				[["employee", titles[0], titles[1]], ["employee_name", titles[0], titles[1]]],
				[["employee", "[REDACTED]", "[REDACTED]"], ["employee_name", "[REDACTED]", "[REDACTED]"]],
			),
			(
				[["employee", titles[1], titles[2]], ["employee_name", titles[1], titles[2]]],
				[["employee", "[REDACTED]", titles[2]], ["employee_name", "[REDACTED]", titles[2]]],
			),
			([third_fix], [third_fix]),
		)
		versions = []
		for minute, (changes, expected) in enumerate(cases, start=1):
			versions.append((self.insert_history(application, changes, minute), "changed", expected))
			versions.append(
				(
					self.insert_history(
						parent, {"row_changed": [["employees", 0, row.name, changes]]}, minute
					),
					"row_changed",
					[["employees", 0, row.name, expected]] if expected else [],
				)
			)
		for issuer, account_subject, _user in reversed(accounts):
			# A deletion renews the cached Employee type, so each deletion sets the option again.
			with patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", 1):
				self.delete_account(issuer, account_subject)
		for version, key, expected in versions:
			version.reload()
			self.assertEqual(json.loads(version.data)[key], expected)
			self.assertNotIn("Synthetic", version.data)

	def test_account_deletion_cleans_a_name_copy_that_changed_after_the_link(self):
		# AJA-6071 finding 1: the link and the copied name change in two history entries. The later entry
		# shows no link change, but its old side still holds the person's name.
		for show_title in (0, 1):
			with self.subTest(show_title=show_title):
				issuer, subject, user = self.make_account()
				moved = f"Synthetic Moved {subject}"
				current = frappe.get_doc(
					doctype="Employee",
					name=f"{subject}-current",
					user_id=user,
					first_name="Synthetic",
					employee_name=moved,
				)
				current.db_insert()
				other = frappe.get_doc(
					doctype="Employee",
					name=f"{subject}-other",
					first_name="Other",
					employee_name="Other Person",
				)
				other.db_insert()
				application = frappe.get_doc(
					doctype="Leave Application",
					name=f"{subject}-leave",
					employee=other.name,
					employee_name="Other Person",
				)
				application.db_insert()
				move = (
					["employee", moved, "Other Person"]
					if show_title
					else ["employee", current.name, other.name]
				)
				status = ["status", "Open", "Approved"]
				cases = (
					(
						[move, status],
						1,
						[["employee", "[REDACTED]", "Other Person"] if show_title else move, status],
					),
					(
						[["employee_name", moved, "Other Person"]],
						2,
						[["employee_name", "[REDACTED]", "Other Person"]],
					),
					(
						[["employee_name", "Other Person", "Other Fixed"]],
						3,
						[["employee_name", "Other Person", "Other Fixed"]],
					),
				)
				versions = [
					(self.insert_history(application, changes, minute), expected)
					for changes, minute, expected in cases
				]
				with patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", show_title):
					self.delete_account(issuer, subject)
				for version, expected in versions:
					version.reload()
					self.assertEqual(json.loads(version.data)["changed"], expected)
					self.assertNotIn("Synthetic", version.data)

	def test_sequential_deletions_of_namesakes_keep_the_shared_title_history(self):
		# AJA-6071 finding 2: two employees share a title. The first deletion removes the first employee's
		# title from the card and its history. The second deletion must still treat the title as shared,
		# so a record that went from one of them to a third employee keeps its history.
		accounts = [self.make_account(), self.make_account()]
		shared = f"Synthetic Same {accounts[0][1]}"
		for _issuer, subject, user in accounts:
			frappe.get_doc(
				doctype="Employee",
				name=f"{subject}-employee",
				user_id=user,
				first_name="Synthetic",
				employee_name=shared,
			).db_insert()
		other = frappe.get_doc(
			doctype="Employee",
			name=f"{accounts[0][1]}-other",
			first_name="Other",
			employee_name="Other Person",
		)
		other.db_insert()
		application = frappe.get_doc(
			doctype="Leave Application",
			name=f"{accounts[0][1]}-leave",
			employee=other.name,
			employee_name="Other Person",
		)
		application.db_insert()
		changes = [["employee", shared, "Other Person"], ["employee_name", shared, "Other Person"]]
		version = self.insert_history(application, changes, 1)
		for issuer, subject, _user in accounts:
			# A deletion renews the cached Employee type, so each deletion sets the option again.
			with patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", 1):
				self.delete_account(issuer, subject)
		version.reload()
		self.assertEqual(json.loads(version.data)["changed"], changes)
		# The deletion record keeps only a digest of the shared title, never the title itself.
		deletion = "Platform Identity Deletion"
		self.assertTrue(frappe.db.exists(deletion, {"shared_titles": ("is", "set")}))
		self.assertFalse(frappe.db.exists(deletion, {"shared_titles": ("like", "%Synthetic%")}))

	def test_account_deletion_skips_a_malformed_history_of_an_unrelated_record(self):
		# AJA-6071 finding 3: another employee's broken history names the person only in a note.
		# The record never linked to the person, so it must not stop the deletion.
		issuer, subject, user = self.make_account()
		title = f"Synthetic Person {subject}"
		current = frappe.get_doc(
			doctype="Employee",
			name=f"{subject}-current",
			user_id=user,
			first_name="Synthetic",
			employee_name=title,
		)
		current.db_insert()
		other = frappe.get_doc(
			doctype="Employee", name=f"{subject}-other", first_name="Other", employee_name="Other Person"
		)
		other.db_insert()
		application = frappe.get_doc(
			doctype="Leave Application",
			name=f"{subject}-leave",
			employee=other.name,
			employee_name="Other Person",
		)
		application.db_insert()
		broken = json.dumps({"comment": f"Approved after a call with {title}"})[:-1]
		version = frappe.get_doc(
			doctype="Version",
			ref_doctype="Leave Application",
			docname=application.name,
			owner="Administrator",
			data=broken,
		)
		version.db_insert()
		self.delete_account(issuer, subject)
		self.assertEqual(frappe.db.get_value("Employee", current.name, "employee_name"), "[REDACTED]")
		version.reload()
		self.assertEqual(version.data, broken)

	def test_account_deletion_cleans_a_stale_name_copy_on_a_record_moved_to_another_employee(self):
		# AJA-6071 review: a record moved from the person to another employee, but its copied name still
		# holds the person's name. The copy is cleaned. The new link and the next employee's name stay.
		for show_title in (0, 1):
			with self.subTest(show_title=show_title):
				issuer, subject, user = self.make_account()
				title = f"Synthetic Stale {subject}"
				current = frappe.get_doc(
					doctype="Employee",
					name=f"{subject}-current",
					user_id=user,
					first_name="Synthetic",
					employee_name=title,
				)
				current.db_insert()
				other = frappe.get_doc(
					doctype="Employee",
					name=f"{subject}-other",
					first_name="Other",
					employee_name="Other Person",
				)
				other.db_insert()
				move = (
					["employee", title, "Other Person"]
					if show_title
					else ["employee", current.name, other.name]
				)
				stale, kept = (
					frappe.get_doc(
						doctype="Leave Application",
						name=f"{subject}-{suffix}",
						employee=other.name,
						employee_name=copied,
					)
					for suffix, copied in (("stale", title), ("kept", "Other Person"))
				)
				for record in (stale, kept):
					record.db_insert()
					self.insert_history(record, [move], 1)
				parent = frappe.get_doc(doctype="Payroll Entry", name=f"{subject}-payroll", docstatus=1)
				parent.db_insert()
				stale_row = parent.append("employees", {"employee": other.name, "employee_name": title})
				kept_row = parent.append(
					"employees", {"employee": other.name, "employee_name": "Other Person"}
				)
				for row in (stale_row, kept_row):
					row.db_insert()
				self.insert_history(
					parent,
					{
						"row_changed": [
							["employees", row.idx, row.name, [move]] for row in (stale_row, kept_row)
						]
					},
					1,
				)
				with patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", show_title):
					self.delete_account(issuer, subject)
				for doctype, record, expected in (
					("Leave Application", stale.name, "[REDACTED]"),
					("Leave Application", kept.name, "Other Person"),
					("Payroll Employee Detail", stale_row.name, "[REDACTED]"),
					("Payroll Employee Detail", kept_row.name, "Other Person"),
				):
					self.assertEqual(
						frappe.db.get_value(doctype, record, ["employee", "employee_name"]),
						(other.name, expected),
					)

	def test_account_deletion_cleans_the_person_name_left_in_a_moved_child_row_history(self):
		# AJA-6071 review: a child row moved from the person to another employee, but its copied name still
		# held the person's name when the row was added, changed or removed. Those history rows keep the next
		# employee's link and their other fields. Only the person's name goes, field by field.
		for show_title in (0, 1):
			with self.subTest(show_title=show_title):
				issuer, subject, user = self.make_account()
				title = f"Synthetic Left {subject}"
				current = frappe.get_doc(
					doctype="Employee",
					name=f"{subject}-current",
					user_id=user,
					first_name="Synthetic",
					employee_name=title,
				)
				current.db_insert()
				other = frappe.get_doc(
					doctype="Employee",
					name=f"{subject}-other",
					first_name="Other",
					employee_name="Other Person",
				)
				other.db_insert()
				move = (
					["employee", title, "Other Person"]
					if show_title
					else ["employee", current.name, other.name]
				)
				kept_move = ["employee", "[REDACTED]", "Other Person"] if show_title else move
				payroll = frappe.get_doc(doctype="Payroll Entry", name=f"{subject}-payroll", docstatus=1)
				payroll.db_insert()
				renamed = payroll.append(
					"employees", {"employee": other.name, "employee_name": "Other Person"}
				)
				renamed.db_insert()
				gone, kept = f"{subject}-gone", f"{subject}-kept"
				left = {"employee": other.name, "employee_name": title, "idx": 1}
				cleaned = {"employee": other.name, "employee_name": "[REDACTED]", "idx": 1}
				other_row = {"name": kept, "employee": other.name, "employee_name": "Other Person", "idx": 2}
				cases = (
					# Added row: the next employee's link with the person's name.
					(
						{"added": [["employees", {"name": renamed.name, **left}], ["employees", other_row]]},
						{
							"added": [
								["employees", {"name": renamed.name, **cleaned}],
								["employees", other_row],
							]
						},
					),
					# Changed row: the link moves, the copied name stays.
					(
						{"row_changed": [["employees", 0, gone, [move, ["idx", 1, 2]]]]},
						{"row_changed": [["employees", 0, gone, [kept_move, ["idx", 1, 2]]]]},
					),
					# Changed row: the copied name changes in a later entry than the link.
					(
						{
							"row_changed": [
								["employees", 0, renamed.name, [["employee_name", title, "Other Person"]]]
							]
						},
						{
							"row_changed": [
								[
									"employees",
									0,
									renamed.name,
									[["employee_name", "[REDACTED]", "Other Person"]],
								]
							]
						},
					),
					# Removed row: the next employee's link with the person's name (the reported finding).
					(
						{"removed": [["employees", {"name": gone, **left}], ["employees", other_row]]},
						{"removed": [["employees", {"name": gone, **cleaned}], ["employees", other_row]]},
					),
				)
				versions = [
					(self.insert_history(payroll, history, minute), expected)
					for minute, (history, expected) in enumerate(cases, start=1)
				]
				# A parent whose history shows the person only by name in an added row, and whose row still
				# holds that name, is found too.
				named_only = frappe.get_doc(doctype="Payroll Entry", name=f"{subject}-named", docstatus=1)
				named_only.db_insert()
				stale = named_only.append("employees", {"employee": other.name, "employee_name": title})
				stale.db_insert()
				versions.append(
					(
						self.insert_history(
							named_only, {"added": [["employees", {"name": stale.name, **left}]]}, 1
						),
						{"added": [["employees", {"name": stale.name, **cleaned}]]},
					)
				)
				with patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", show_title):
					self.delete_account(issuer, subject)
				for version, expected in versions:
					version.reload()
					self.assertEqual(json.loads(version.data), expected)
					self.assertNotIn("Synthetic", version.data)
				self.assertEqual(
					frappe.db.get_value("Payroll Employee Detail", stale.name, ["employee", "employee_name"]),
					(other.name, "[REDACTED]"),
				)
				self.assertEqual(
					frappe.db.get_value(
						"Payroll Employee Detail", renamed.name, ["employee", "employee_name"]
					),
					(other.name, "Other Person"),
				)

	def test_account_deletion_keeps_the_child_row_history_of_the_next_employee(self):
		# AJA-4982 review: a child row moved to another employee. Only the person's time on the row is cleaned.
		for show_title in (0, 1):
			with self.subTest(show_title=show_title):
				issuer, subject, user = self.make_account()
				current = frappe.get_doc(
					doctype="Employee",
					name=f"{subject}-current",
					user_id=user,
					first_name="Synthetic",
					employee_name="Synthetic Moved",
				)
				current.db_insert()
				other = frappe.get_doc(
					doctype="Employee",
					name=f"{subject}-other",
					first_name="Other",
					employee_name="Other Person",
				)
				other.db_insert()
				parent = frappe.get_doc(doctype="Payroll Entry", name=f"{subject}-payroll", docstatus=1)
				parent.db_insert()
				row = parent.append("employees", {"employee": other.name, "employee_name": "Other Fixed"})
				row.db_insert()
				# With a title in the link, the history names the person by title, not by record name.
				move = (
					["employee", "Synthetic Moved", "Other Person"]
					if show_title
					else ["employee", current.name, other.name]
				)
				other_fix = ["employee_name", "Other Person", "Other Fixed"]
				cases = (
					(
						[["employee_name", "Synthetic Old", "Synthetic Moved"], ["idx", 1, 2]],
						1,
						[["idx", 1, 2]],
					),
					(
						[move, ["employee_name", "Synthetic Moved", "Other Person"]],
						2,
						[
							["employee", "[REDACTED]", "Other Person"] if show_title else move,
							["employee_name", "[REDACTED]", "Other Person"],
						],
					),
					([other_fix], 3, [other_fix]),
				)
				versions = [
					(
						self.insert_history(
							parent, {"row_changed": [["employees", 0, row.name, changes]]}, minute
						),
						[["employees", 0, row.name, expected]] if expected else [],
					)
					for changes, minute, expected in cases
				]
				with patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", show_title):
					self.delete_account(issuer, subject)
				for version, expected in versions:
					version.reload()
					self.assertEqual(json.loads(version.data)["row_changed"], expected)
					self.assertNotIn("Synthetic", version.data)

	def with_composed_name_copy(self, doctype, field, separator):
		"""Declares `field` of a listed name copy as composed: the name, the separator, then other text."""
		get_hooks = frappe.get_hooks

		def extended(hook=None, *args, **kwargs):
			hook_value = get_hooks(hook, *args, **kwargs)
			if hook != "user_data_fields":
				return hook_value
			hook_value = deepcopy(hook_value)
			for ref in hook_value:
				for spec in ref.get("linked_name_copies") or ():
					if spec.get("doctype") == doctype and field in spec.get("fields", ()):
						spec.setdefault("composed_fields", {})[field] = separator
			return hook_value

		return patch.object(frappe, "get_hooks", side_effect=extended)

	def make_moved_pair(self, subject, user, title, other_title="Other Person"):
		"""The person's employee record and the employee that a moved record links to now."""
		current = frappe.get_doc(
			doctype="Employee",
			name=f"{subject}-current",
			user_id=user,
			first_name="Synthetic",
			employee_name=title,
		)
		current.db_insert()
		other = frappe.get_doc(
			doctype="Employee", name=f"{subject}-other", first_name="Other", employee_name=other_title
		)
		other.db_insert()
		return current, other

	def make_activity_cost(self, name, employee, employee_name, title):
		cost = frappe.get_doc(
			doctype="Activity Cost",
			name=name,
			employee=employee.name,
			employee_name=employee_name,
			activity_type="Design",
			title=title,
		)
		cost.db_insert()
		return cost

	def test_hook_composed_fields_are_selected_copy_fields(self):
		# AJA-6544 section 3: a composed field is one of the selected fields and has a separator.
		composed = {}
		for ref in frappe.get_hooks("user_data_fields"):
			if ref.get("doctype") != "Employee":
				continue
			for spec in ref.get("linked_name_copies") or ():
				for field, separator in (spec.get("composed_fields") or {}).items():
					with self.subTest(doctype=spec["doctype"], field=field):
						self.assertIn(field, spec["fields"])
						self.assertIsInstance(separator, str)
						self.assertTrue(separator)
					composed[spec["doctype"], field] = separator
		# The installed ERPNext writes the employee name, the separator and the activity type.
		cost = frappe.new_doc("Activity Cost")
		cost.update(
			{"employee": "synthetic-employee", "employee_name": "Synthetic Name", "activity_type": "Design"}
		)
		cost.set_title()
		separator = composed.get(("Activity Cost", "title"))
		self.assertEqual(separator, " for ")
		self.assertEqual(cost.title, f"Synthetic Name{separator}Design")

	def test_account_deletion_keeps_a_display_name_equal_to_the_deleted_record_id(self):
		# AJA-6544 B-2: the person's record name is the display name of another employee. In a copied
		# field it then names the other employee, so it stays in the record and in its history.
		issuer, subject, user = self.make_account()
		current, other = self.make_moved_pair(
			subject, user, "Synthetic Own", other_title=f"{subject}-current"
		)
		application = frappe.get_doc(
			doctype="Leave Application",
			name=f"{subject}-leave",
			employee=other.name,
			employee_name=current.name,
		)
		application.db_insert()
		cases = (
			[["employee", current.name, other.name], ["status", "Open", "Approved"]],
			[["employee_name", "Other Earlier", current.name]],
		)
		versions = [
			(self.insert_history(application, changes, minute), changes)
			for minute, changes in enumerate(cases, start=1)
		]
		self.delete_account(issuer, subject)
		for version, expected in versions:
			version.reload()
			self.assertEqual(json.loads(version.data)["changed"], expected)
		self.assertEqual(
			frappe.db.get_value("Leave Application", application.name, ["employee", "employee_name"]),
			(other.name, current.name),
		)

	def test_account_deletion_cleans_an_own_display_name_equal_to_the_record_id(self):
		# AJA-6641: the person's display name is the person's own record name, and no other employee has
		# it. A record moved to another employee still holds it as a full name. It leaves the copied field
		# and its history. The link keeps the record name, so a later deletion can still read the holder.
		for show_title in (0, 1):
			issuer, subject, user = self.make_account()
			own = f"{subject}-current"
			_current, other = self.make_moved_pair(subject, user, own)
			move = ["employee", own, "Other Person" if show_title else other.name]
			# With titles in links the history shows the title there, so the person's side goes.
			kept_move = ["employee", "[REDACTED]", "Other Person"] if show_title else move
			stale, kept = (
				frappe.get_doc(
					doctype="Leave Application",
					name=f"{subject}-{suffix}",
					employee=other.name,
					employee_name=copied,
				)
				for suffix, copied in (("stale", own), ("kept", "Other Person"))
			)
			for record in (stale, kept):
				record.db_insert()
			cases = (
				(stale, [move], [kept_move]),
				(kept, [move], [kept_move]),
				(
					kept,
					[["employee_name", own, "Other Person"]],
					[["employee_name", "[REDACTED]", "Other Person"]],
				),
			)
			versions = [
				(self.insert_history(record, changes, minute), expected)
				for minute, (record, changes, expected) in enumerate(cases, start=1)
			]
			with patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", show_title):
				self.delete_account(issuer, subject)
			with self.subTest(show_title=show_title, cell="current"):
				for record, expected in ((stale, "[REDACTED]"), (kept, "Other Person")):
					self.assertEqual(
						frappe.db.get_value("Leave Application", record.name, ["employee", "employee_name"]),
						(other.name, expected),
					)
			with self.subTest(show_title=show_title, cell="changed"):
				for version, expected in versions:
					version.reload()
					self.assertEqual(json.loads(version.data)["changed"], expected)

	def test_account_deletion_cleans_a_composed_title_of_an_own_display_name_equal_to_the_record_id(self):
		# AJA-6641: as above, in a composed title. The reported value is "<record name> for Design": it
		# stayed readable in the history of a record that had moved to another employee.
		for show_title in (0, 1):
			issuer, subject, user = self.make_account()
			own = f"{subject}-current"
			_current, other = self.make_moved_pair(subject, user, own)
			move = ["employee", own, "Other Person" if show_title else other.name]
			kept_move = ["employee", "[REDACTED]", "Other Person"] if show_title else move
			stale = self.make_activity_cost(f"{subject}-stale", other, "Other Person", f"{own} for Design")
			cost = self.make_activity_cost(
				f"{subject}-cost", other, "Other Person", "Other Person for Review"
			)
			next_title = ["title", "Other Person for Design", "Other Person for Review"]
			cases = (
				(stale, [move], [kept_move]),
				(cost, [move], [kept_move]),
				(
					cost,
					[["title", f"{own} for Design", "Other Person for Design"]],
					[["title", "[REDACTED]", "Other Person for Design"]],
				),
				(cost, [next_title], [next_title]),
			)
			versions = [
				(self.insert_history(record, changes, minute), expected)
				for minute, (record, changes, expected) in enumerate(cases, start=1)
			]
			with patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", show_title):
				self.delete_account(issuer, subject)
			with self.subTest(show_title=show_title, cell="current"):
				for record, expected in ((stale, "[REDACTED]"), (cost, "Other Person for Review")):
					self.assertEqual(
						frappe.db.get_value(
							"Activity Cost", record.name, ["employee", "employee_name", "title"]
						),
						(other.name, "Other Person", expected),
					)
			with self.subTest(show_title=show_title, cell="changed"):
				for version, expected in versions:
					version.reload()
					self.assertEqual(json.loads(version.data)["changed"], expected)

	def test_account_deletion_cleans_an_own_display_name_equal_to_the_record_id_in_child_rows(self):
		# AJA-6641: as above, in a child row that moved to another employee: in the row itself and in the
		# added, changed and removed parts of the parent's history. The row keeps the next employee's link.
		for show_title in (0, 1):
			issuer, subject, user = self.make_account()
			own = f"{subject}-current"
			_current, other = self.make_moved_pair(subject, user, own)
			move = ["employee", own, "Other Person" if show_title else other.name]
			kept_move = ["employee", "[REDACTED]", "Other Person"] if show_title else move
			payroll = frappe.get_doc(doctype="Payroll Entry", name=f"{subject}-payroll", docstatus=1)
			payroll.db_insert()
			renamed = payroll.append("employees", {"employee": other.name, "employee_name": "Other Person"})
			renamed.db_insert()
			gone, kept = f"{subject}-gone", f"{subject}-kept"
			left = {"employee": other.name, "employee_name": own, "idx": 1}
			cleaned = {"employee": other.name, "employee_name": "[REDACTED]", "idx": 1}
			other_row = {"name": kept, "employee": other.name, "employee_name": "Other Person", "idx": 2}
			# A parent whose history shows the person only by name in an added row. Its row still holds it.
			named_only = frappe.get_doc(doctype="Payroll Entry", name=f"{subject}-named", docstatus=1)
			named_only.db_insert()
			stale = named_only.append("employees", {"employee": other.name, "employee_name": own})
			stale.db_insert()
			name_change = ["employee_name", own, "Other Person"]
			cases = {
				"added": (
					payroll,
					{"added": [["employees", {"name": renamed.name, **left}], ["employees", other_row]]},
					{"added": [["employees", {"name": renamed.name, **cleaned}], ["employees", other_row]]},
				),
				"changed with the link": (
					payroll,
					{"row_changed": [["employees", 0, gone, [move, ["idx", 1, 2]]]]},
					{"row_changed": [["employees", 0, gone, [kept_move, ["idx", 1, 2]]]]},
				),
				"changed": (
					payroll,
					{"row_changed": [["employees", 0, renamed.name, [name_change]]]},
					{
						"row_changed": [
							["employees", 0, renamed.name, [["employee_name", "[REDACTED]", "Other Person"]]]
						]
					},
				),
				"removed": (
					payroll,
					{"removed": [["employees", {"name": gone, **left}], ["employees", other_row]]},
					{"removed": [["employees", {"name": gone, **cleaned}], ["employees", other_row]]},
				),
				"added, the only trace": (
					named_only,
					{"added": [["employees", {"name": stale.name, **left}]]},
					{"added": [["employees", {"name": stale.name, **cleaned}]]},
				),
			}
			versions = {
				cell: (self.insert_history(parent, history, minute), expected)
				for minute, (cell, (parent, history, expected)) in enumerate(cases.items(), start=1)
			}
			with patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", show_title):
				self.delete_account(issuer, subject)
			with self.subTest(show_title=show_title, cell="current"):
				for row, expected in ((stale, "[REDACTED]"), (renamed, "Other Person")):
					self.assertEqual(
						frappe.db.get_value(
							"Payroll Employee Detail", row.name, ["employee", "employee_name"]
						),
						(other.name, expected),
					)
			for cell, (version, expected) in versions.items():
				with self.subTest(show_title=show_title, cell=cell):
					version.reload()
					self.assertEqual(json.loads(version.data), expected)

	def test_account_deletion_cleans_a_name_copy_whose_history_shows_no_link_change(self):
		# AJA-6717: a record went from the person to another employee, and no history entry shows the link
		# change. Only a change of the copied name or of the composed title shows the person's name. The
		# name leaves the history and, where it still stands, the record. The next employee's link, name
		# and own changes stay.
		for show_title in (0, 1):
			issuer, subject, user = self.make_account()
			title = f"Synthetic Unlinked {subject}"
			_current, other = self.make_moved_pair(subject, user, title)
			leave_stale, leave_fixed, leave_kept = (
				frappe.get_doc(
					doctype="Leave Application",
					name=f"{subject}-{suffix}",
					employee=other.name,
					employee_name=copied,
				)
				for suffix, copied in (("stale", title), ("fixed", "Other Person"), ("kept", "Other Person"))
			)
			for record in (leave_stale, leave_fixed, leave_kept):
				record.db_insert()
			cost_stale = self.make_activity_cost(
				f"{subject}-cost-stale", other, "Other Person", f"{title} for Design"
			)
			cost_fixed = self.make_activity_cost(
				f"{subject}-cost-fixed", other, "Other Person", "Other Person for Design"
			)
			other_name = ["employee_name", "Other Earlier", "Other Person"]
			other_title = ["title", "Other Person for Review", "Other Person for Design"]
			cases = {
				"full name, still in the record": (
					leave_stale,
					[["employee_name", "Other Earlier", title], ["status", "Open", "Approved"]],
					[["employee_name", "Other Earlier", "[REDACTED]"], ["status", "Open", "Approved"]],
				),
				"full name, corrected": (
					leave_fixed,
					[["employee_name", title, "Other Person"]],
					[["employee_name", "[REDACTED]", "Other Person"]],
				),
				"composed title, still in the record": (
					cost_stale,
					[["title", "Other Person for Design", f"{title} for Design"]],
					[["title", "Other Person for Design", "[REDACTED]"]],
				),
				"composed title, corrected": (
					cost_fixed,
					[["title", f"{title} for Design", "Other Person for Design"]],
					[["title", "[REDACTED]", "Other Person for Design"]],
				),
				"next employee, full name": (leave_kept, [other_name], [other_name]),
				"next employee, composed title": (cost_fixed, [other_title], [other_title]),
			}
			versions = {
				cell: (self.insert_history(record, changes, minute), expected)
				for minute, (cell, (record, changes, expected)) in enumerate(cases.items(), start=1)
			}
			with patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", show_title):
				self.delete_account(issuer, subject)
			for cell, (version, expected) in versions.items():
				with self.subTest(show_title=show_title, cell=cell):
					version.reload()
					self.assertEqual(json.loads(version.data)["changed"], expected)
			with self.subTest(show_title=show_title, cell="current full name"):
				for record, expected in (
					(leave_stale, "[REDACTED]"),
					(leave_fixed, "Other Person"),
					(leave_kept, "Other Person"),
				):
					self.assertEqual(
						frappe.db.get_value("Leave Application", record.name, ["employee", "employee_name"]),
						(other.name, expected),
					)
			with self.subTest(show_title=show_title, cell="current composed title"):
				for record, expected in ((cost_stale, "[REDACTED]"), (cost_fixed, "Other Person for Design")):
					self.assertEqual(
						frappe.db.get_value(
							"Activity Cost", record.name, ["employee", "employee_name", "title"]
						),
						(other.name, "Other Person", expected),
					)

	def test_account_deletion_keeps_a_namesake_name_copy_whose_history_shows_no_link_change(self):
		# AJA-6717: as above, but another employee has the same display name. The name does not tell the
		# two apart, so the record and its history keep it.
		issuer, subject, user = self.make_account()
		shared = f"Synthetic Shared {subject}"
		_current, other = self.make_moved_pair(subject, user, shared)
		frappe.get_doc(
			doctype="Employee", name=f"{subject}-namesake", first_name="Synthetic", employee_name=shared
		).db_insert()
		application = frappe.get_doc(
			doctype="Leave Application", name=f"{subject}-leave", employee=other.name, employee_name=shared
		)
		application.db_insert()
		cost = self.make_activity_cost(f"{subject}-cost", other, "Other Person", f"{shared} for Design")
		cases = (
			(application, [["employee_name", "Other Earlier", shared]]),
			(cost, [["title", "Other Person for Design", f"{shared} for Design"]]),
		)
		versions = [
			(self.insert_history(record, changes, minute), changes)
			for minute, (record, changes) in enumerate(cases, start=1)
		]
		self.delete_account(issuer, subject)
		for version, expected in versions:
			version.reload()
			self.assertEqual(json.loads(version.data)["changed"], expected)
		self.assertEqual(
			frappe.db.get_value("Leave Application", application.name, ["employee", "employee_name"]),
			(other.name, shared),
		)
		self.assertEqual(frappe.db.get_value("Activity Cost", cost.name, "title"), f"{shared} for Design")

	def test_account_deletion_cleans_a_child_row_name_copy_whose_history_shows_no_link_change(self):
		# AJA-6717: the same for a child row. The parent's history shows only a change of the copied name.
		for show_title in (0, 1):
			issuer, subject, user = self.make_account()
			title = f"Synthetic Unlinked {subject}"
			_current, other = self.make_moved_pair(subject, user, title)
			rows = {}
			for suffix, copied in (("stale", title), ("fixed", "Other Person"), ("kept", "Other Person")):
				parent = frappe.get_doc(doctype="Payroll Entry", name=f"{subject}-{suffix}", docstatus=1)
				parent.db_insert()
				row = parent.append("employees", {"employee": other.name, "employee_name": copied})
				row.db_insert()
				rows[suffix] = (parent, row)
			other_name = ["employee_name", "Other Earlier", "Other Person"]
			cases = {
				"stale": (
					["employee_name", "Other Earlier", title],
					["employee_name", "Other Earlier", "[REDACTED]"],
				),
				"fixed": (
					["employee_name", title, "Other Person"],
					["employee_name", "[REDACTED]", "Other Person"],
				),
				"kept": (other_name, other_name),
			}
			versions = {}
			for minute, (cell, (change, expected)) in enumerate(cases.items(), start=1):
				parent, row = rows[cell]
				history = {"row_changed": [["employees", 0, row.name, [change, ["idx", 1, 2]]]]}
				versions[cell] = (
					self.insert_history(parent, history, minute),
					[["employees", 0, row.name, [expected, ["idx", 1, 2]]]],
				)
			with patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", show_title):
				self.delete_account(issuer, subject)
			for cell, (version, expected) in versions.items():
				with self.subTest(show_title=show_title, cell=f"history, {cell}"):
					version.reload()
					self.assertEqual(json.loads(version.data)["row_changed"], expected)
			for cell, expected in (
				("stale", "[REDACTED]"),
				("fixed", "Other Person"),
				("kept", "Other Person"),
			):
				with self.subTest(show_title=show_title, cell=f"current, {cell}"):
					self.assertEqual(
						frappe.db.get_value(
							"Payroll Employee Detail", rows[cell][1].name, ["employee", "employee_name"]
						),
						(other.name, expected),
					)

	def test_account_deletion_cleans_a_name_copy_that_no_history_shows(self):
		# AJA-6717: a record or child row links to another employee and still holds the person's name. No
		# history entry shows the person at all. The name leaves the copied field. The link stays, and so
		# do the next employee's name and a name that another employee shares.
		issuer, subject, user = self.make_account()
		title = f"Synthetic Silent {subject}"
		shared = f"Synthetic Shared {subject}"
		_current, other = self.make_moved_pair(subject, user, title)
		for label, employee_name in (("namesake", shared), ("longer", f"{title} for Design")):
			frappe.get_doc(
				doctype="Employee",
				name=f"{subject}-{label}",
				first_name="Synthetic",
				employee_name=employee_name,
			).db_insert()
		leaves = {}
		for suffix, copied in (("stale", title), ("kept", "Other Person"), ("lower", title.lower())):
			leaves[suffix] = frappe.get_doc(
				doctype="Leave Application",
				name=f"{subject}-{suffix}",
				employee=other.name,
				employee_name=copied,
			)
			leaves[suffix].db_insert()
		costs = {
			"stale": self.make_activity_cost(
				f"{subject}-cost-stale", other, "Other Person", f"{title} for Review"
			),
			"kept": self.make_activity_cost(
				f"{subject}-cost-kept", other, "Other Person", "Other Person for Design"
			),
			# "<title> for Design" is another employee's name, so this title belongs to that employee.
			"longer": self.make_activity_cost(
				f"{subject}-cost-longer", other, "Other Person", f"{title} for Design for Review"
			),
		}
		parent = frappe.get_doc(doctype="Payroll Entry", name=f"{subject}-payroll", docstatus=1)
		parent.db_insert()
		child_rows = {}
		for suffix, copied in (("stale", title), ("kept", "Other Person")):
			child_rows[suffix] = parent.append("employees", {"employee": other.name, "employee_name": copied})
			child_rows[suffix].db_insert()
		self.delete_account(issuer, subject)
		expected_leaves = {"stale": "[REDACTED]", "kept": "Other Person", "lower": title.lower()}
		for suffix, expected in expected_leaves.items():
			with self.subTest(cell=f"record, full name, {suffix}"):
				self.assertEqual(
					frappe.db.get_value(
						"Leave Application", leaves[suffix].name, ["employee", "employee_name"]
					),
					(other.name, expected),
				)
		expected_costs = {
			"stale": "[REDACTED]",
			"kept": "Other Person for Design",
			"longer": f"{title} for Design for Review",
		}
		for suffix, expected in expected_costs.items():
			with self.subTest(cell=f"record, composed title, {suffix}"):
				self.assertEqual(
					frappe.db.get_value(
						"Activity Cost", costs[suffix].name, ["employee", "employee_name", "title"]
					),
					(other.name, "Other Person", expected),
				)
		for suffix, expected in (("stale", "[REDACTED]"), ("kept", "Other Person")):
			with self.subTest(cell=f"child row, {suffix}"):
				self.assertEqual(
					frappe.db.get_value(
						"Payroll Employee Detail", child_rows[suffix].name, ["employee", "employee_name"]
					),
					(other.name, expected),
				)

	def test_account_deletion_cleans_a_stale_composed_title_on_a_record_moved_to_another_employee(self):
		# AJA-6071 review: a record moved from the person to another employee. Its title still holds the
		# person's name, followed by the separator and the activity type. The whole title is cleaned.
		for show_title in (0, 1):
			with self.subTest(show_title=show_title):
				issuer, subject, user = self.make_account()
				title = f"Synthetic Stale {subject}"
				current, other = self.make_moved_pair(subject, user, title)
				move = (
					["employee", title, "Other Person"]
					if show_title
					else ["employee", current.name, other.name]
				)
				stale = self.make_activity_cost(
					f"{subject}-stale", other, "Other Person", f"{title} for Design"
				)
				kept = self.make_activity_cost(
					f"{subject}-kept", other, "Other Person", "Other Person for Design"
				)
				for record in (stale, kept):
					self.insert_history(record, [move], 1)
				with patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", show_title):
					self.delete_account(issuer, subject)
				for record, expected in ((stale, "[REDACTED]"), (kept, "Other Person for Design")):
					self.assertEqual(
						frappe.db.get_value(
							"Activity Cost", record.name, ["employee", "employee_name", "title"]
						),
						(other.name, "Other Person", expected),
					)

	def test_account_deletion_cleans_a_composed_title_that_changed_after_the_link(self):
		# AJA-6071 review: the link and the composed title change in two history entries. The later entry
		# shows no link change, but its old side still starts with the person's name.
		for show_title in (0, 1):
			with self.subTest(show_title=show_title):
				issuer, subject, user = self.make_account()
				moved = f"Synthetic Moved {subject}"
				current, other = self.make_moved_pair(subject, user, moved)
				cost = self.make_activity_cost(
					f"{subject}-cost", other, "Other Person", "Other Person for Review"
				)
				move = (
					["employee", moved, "Other Person"]
					if show_title
					else ["employee", current.name, other.name]
				)
				next_title = ["title", "Other Person for Design", "Other Person for Review"]
				cases = (
					([move], [["employee", "[REDACTED]", "Other Person"] if show_title else move]),
					(
						[["title", f"{moved} for Design", "Other Person for Design"]],
						[["title", "[REDACTED]", "Other Person for Design"]],
					),
					([next_title], [next_title]),
				)
				versions = [
					(self.insert_history(cost, changes, minute), expected)
					for minute, (changes, expected) in enumerate(cases, start=1)
				]
				with patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", show_title):
					self.delete_account(issuer, subject)
				for version, expected in versions:
					version.reload()
					self.assertEqual(json.loads(version.data)["changed"], expected)
					self.assertNotIn("Synthetic", version.data)

	def test_account_deletion_cleans_a_composed_copy_in_child_row_history(self):
		# AJA-6544 B-5: a child row moved to another employee. Its composed copy still starts with the
		# person's name in the row and in the added, changed and removed parts of the parent's history.
		for show_title in (0, 1):
			with self.subTest(show_title=show_title):
				issuer, subject, user = self.make_account()
				title = f"Synthetic Left {subject}"
				current, other = self.make_moved_pair(subject, user, title)
				move = (
					["employee", title, "Other Person"]
					if show_title
					else ["employee", current.name, other.name]
				)
				kept_move = ["employee", "[REDACTED]", "Other Person"] if show_title else move
				composed, next_composed = f"{title} for Design", "Other Person for Design"
				payroll = frappe.get_doc(doctype="Payroll Entry", name=f"{subject}-payroll", docstatus=1)
				payroll.db_insert()
				stale = payroll.append("employees", {"employee": other.name, "employee_name": composed})
				stale.db_insert()
				gone, kept = f"{subject}-gone", f"{subject}-kept"
				left = {"employee": other.name, "employee_name": composed, "idx": 1}
				cleaned = {"employee": other.name, "employee_name": "[REDACTED]", "idx": 1}
				other_row = {"name": kept, "employee": other.name, "employee_name": next_composed, "idx": 2}
				cases = (
					(
						{"added": [["employees", {"name": stale.name, **left}], ["employees", other_row]]},
						{"added": [["employees", {"name": stale.name, **cleaned}], ["employees", other_row]]},
					),
					(
						{"row_changed": [["employees", 0, gone, [move, ["idx", 1, 2]]]]},
						{"row_changed": [["employees", 0, gone, [kept_move, ["idx", 1, 2]]]]},
					),
					(
						{
							"row_changed": [
								["employees", 0, gone, [["employee_name", composed, next_composed]]]
							]
						},
						{
							"row_changed": [
								["employees", 0, gone, [["employee_name", "[REDACTED]", next_composed]]]
							]
						},
					),
					(
						{"removed": [["employees", {"name": gone, **left}], ["employees", other_row]]},
						{"removed": [["employees", {"name": gone, **cleaned}], ["employees", other_row]]},
					),
				)
				versions = [
					(self.insert_history(payroll, history, minute), expected)
					for minute, (history, expected) in enumerate(cases, start=1)
				]
				with (
					self.with_composed_name_copy("Payroll Employee Detail", "employee_name", " for "),
					patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", show_title),
				):
					self.delete_account(issuer, subject)
				for version, expected in versions:
					version.reload()
					self.assertEqual(json.loads(version.data), expected)
					self.assertNotIn("Synthetic", version.data)
				self.assertEqual(
					frappe.db.get_value("Payroll Employee Detail", stale.name, ["employee", "employee_name"]),
					(other.name, "[REDACTED]"),
				)

	def test_account_deletion_keeps_a_composed_title_of_a_namesake_with_a_longer_name(self):
		# AJA-6544 section 3: the next employee's name starts with the person's name. The title does not
		# hold the person's name followed by the separator, so it stays.
		issuer, subject, user = self.make_account()
		title = f"Synthetic Short {subject}"
		longer = f"{title} Longer"
		current, other = self.make_moved_pair(subject, user, title, other_title=longer)
		cost = self.make_activity_cost(f"{subject}-cost", other, longer, f"{longer} for Design")
		cases = (
			[["employee", current.name, other.name]],
			[["title", f"{longer} for Draft", f"{longer} for Design"]],
		)
		versions = [
			(self.insert_history(cost, changes, minute), changes)
			for minute, changes in enumerate(cases, start=1)
		]
		self.delete_account(issuer, subject)
		for version, expected in versions:
			version.reload()
			self.assertEqual(json.loads(version.data)["changed"], expected)
		self.assertEqual(
			frappe.db.get_value("Activity Cost", cost.name, ["employee_name", "title"]),
			(longer, f"{longer} for Design"),
		)

	def test_account_deletion_keeps_a_composed_title_that_starts_with_a_longer_known_name(self):
		# AJA-6544 section 3: the next employee's name is the person's name, the separator and more text.
		# A title can then start with both names. The longer known name comes first, so the title stays.
		issuer, subject, user = self.make_account()
		title = f"Synthetic Short {subject}"
		longer = f"{title} for Lead"
		current, other = self.make_moved_pair(subject, user, title, other_title=longer)
		cost = self.make_activity_cost(f"{subject}-cost", other, longer, f"{longer} for Design")
		cases = (
			[["employee", current.name, other.name]],
			[["title", f"{longer} for Draft", f"{longer} for Design"]],
		)
		versions = [
			(self.insert_history(cost, changes, minute), changes)
			for minute, changes in enumerate(cases, start=1)
		]
		self.delete_account(issuer, subject)
		for version, expected in versions:
			version.reload()
			self.assertEqual(json.loads(version.data)["changed"], expected)
		self.assertEqual(
			frappe.db.get_value("Activity Cost", cost.name, ["employee_name", "title"]),
			(longer, f"{longer} for Design"),
		)

	def test_sequential_deletions_of_namesakes_keep_the_shared_composed_title(self):
		# AJA-6544 section 3: two employees share a name. A composed title that starts with it names
		# neither of them, also after the first deletion took the name from the first employee's record.
		accounts = [self.make_account(), self.make_account()]
		shared = f"Synthetic Same {accounts[0][1]}"
		employees = []
		for _issuer, subject, user in accounts:
			employee = frappe.get_doc(
				doctype="Employee",
				name=f"{subject}-employee",
				user_id=user,
				first_name="Synthetic",
				employee_name=shared,
			)
			employee.db_insert()
			employees.append(employee)
		other = frappe.get_doc(
			doctype="Employee",
			name=f"{accounts[0][1]}-other",
			first_name="Other",
			employee_name="Other Person",
		)
		other.db_insert()
		cost = self.make_activity_cost(
			f"{accounts[0][1]}-cost", other, "Other Person", f"{shared} for Design"
		)
		cases = (
			[["employee", employees[0].name, employees[1].name]],
			[["employee", employees[1].name, other.name]],
			[["title", f"{shared} for Draft", f"{shared} for Design"]],
		)
		versions = [
			(self.insert_history(cost, changes, minute), changes)
			for minute, changes in enumerate(cases, start=1)
		]
		for issuer, subject, _user in accounts:
			self.delete_account(issuer, subject)
		for version, expected in versions:
			version.reload()
			self.assertEqual(json.loads(version.data)["changed"], expected)
		self.assertEqual(frappe.db.get_value("Activity Cost", cost.name, "title"), f"{shared} for Design")

	def test_account_deletion_keeps_a_name_copy_with_different_case(self):
		# AJA-6544 B-8: Frappe copies the name as it is. A value with other letter case is not the copy.
		issuer, subject, user = self.make_account()
		title = f"Synthetic Case {subject}"
		lower = title.lower()
		current, other = self.make_moved_pair(subject, user, title)
		cost = self.make_activity_cost(f"{subject}-cost", other, lower, f"{lower} for Design")
		cases = (
			[["employee", current.name, other.name]],
			[
				["employee_name", lower, "Other Person"],
				["title", f"{lower} for Draft", f"{lower} for Design"],
			],
		)
		versions = [
			(self.insert_history(cost, changes, minute), changes)
			for minute, changes in enumerate(cases, start=1)
		]
		self.delete_account(issuer, subject)
		for version, expected in versions:
			version.reload()
			self.assertEqual(json.loads(version.data)["changed"], expected)
		self.assertEqual(
			frappe.db.get_value("Activity Cost", cost.name, ["employee_name", "title"]),
			(lower, f"{lower} for Design"),
		)

	# AJA-6786: Version data that does not have Frappe's shape. "NAME" stands for a name in the test.
	MALFORMED_HISTORIES = (
		# 1: a part is not a list.
		{"changed": 1, "note": "NAME"},
		{"added": 1, "note": "NAME"},
		{"removed": "NAME"},
		{"row_changed": 1, "note": "NAME"},
		# 2: an item is not a list, or has the wrong length.
		{"changed": ["NAME"]},
		{"changed": [["employee_name", "NAME"]]},
		{"added": ["NAME"]},
		{"removed": [["employees"]], "note": "NAME"},
		{"row_changed": [["employees", 0, "NAME"]]},
		{"row_changed": [["employees", 0, "row", [["employee_name", "NAME"]]]]},
		# 3: a field name or a table name is not a text.
		{"changed": [[[], "NAME", "note"]]},
		{"changed": [[{}, "NAME", "note"]]},
		{"added": [[[], {"employee_name": "NAME"}]]},
		{"row_changed": [[{}, 0, "row", [["employee_name", "NAME", "note"]]]]},
		{"row_changed": [["employees", 0, "row", [[[], "NAME", "note"]]]]},
		# 4: a row name is a list.
		{"added": [["employees", {"name": ["row"], "employee_name": "NAME"}]]},
		{"row_changed": [["employees", 0, ["row"], [["employee_name", "NAME", "note"]]]]},
		# 5: a child row is not a dictionary.
		{"added": [["employees", "NAME"]]},
		{"removed": [["employees", ["NAME"]]]},
	)
	# The shape is right, but an old or new value is not a text. Such an entry never stops a deletion.
	ODD_VALUE_HISTORIES = (
		{"changed": [["employee_name", ["NAME"], {"note": "NAME"}]]},
		{"added": [["employees", {"name": "row", "employee_name": ["NAME"]}]]},
		{"row_changed": [["employees", 0, "row", [["employee_name", ["NAME"], 5]]]]},
	)

	def named_history(self, shape, name):
		return json.loads(json.dumps(shape).replace("NAME", name))

	def make_records_of(self, subject, employee, employee_name, suffix):
		"""A leave application and a payroll entry with one row. Both link to `employee`."""
		application = frappe.get_doc(
			doctype="Leave Application",
			name=f"{subject}-{suffix}-leave",
			employee=employee.name,
			employee_name=employee_name,
		)
		application.db_insert()
		payroll = frappe.get_doc(doctype="Payroll Entry", name=f"{subject}-{suffix}-payroll", docstatus=1)
		payroll.db_insert()
		payroll.append("employees", {"employee": employee.name, "employee_name": employee_name}).db_insert()
		return application, payroll

	def assert_deletion_asks_for_repair(self, issuer, subject, record, history):
		"""The deletion stops with the repair message that names the Version record. Nothing stays written."""
		frappe.db.savepoint("malformed_history")
		version = self.insert_history(record, history, 1)
		try:
			with self.assertRaisesRegex(frappe.ValidationError, f"Repair Version record {version.name} "):
				self.delete_account(issuer, subject)
		finally:
			frappe.db.rollback(save_point="malformed_history")

	def test_account_deletion_skips_every_malformed_history_found_only_by_a_name(self):
		# AJA-6786 findings 1 and 2: records of another employee name the person only in a note. Their
		# malformed histories must not stop the deletion, whatever the broken part is. They stay as they are.
		issuer, subject, user = self.make_account()
		title = f"Synthetic Noted {subject}"
		current, other = self.make_moved_pair(subject, user, title)
		application, payroll = self.make_records_of(subject, other, "Other Person", "other")
		versions = []
		for minute, shape in enumerate((*self.MALFORMED_HISTORIES, *self.ODD_VALUE_HISTORIES), start=1):
			history = self.named_history(shape, title)
			for record in (other, application, payroll):
				versions.append((self.insert_history(record, history, minute), history))
		self.delete_account(issuer, subject)
		self.assertEqual(frappe.db.get_value("Employee", current.name, "employee_name"), "[REDACTED]")
		for version, history in versions:
			version.reload()
			self.assertEqual(json.loads(version.data), history)

	def test_account_deletion_asks_for_repair_of_a_malformed_history_found_by_the_record_name(self):
		# AJA-6786: the history of another employee's record holds the person's record name. That is the
		# person's identifier, so a malformed entry stops the deletion with the repair message.
		issuer, subject, user = self.make_account()
		current, other = self.make_moved_pair(subject, user, f"Synthetic Named {subject}")
		records = self.make_records_of(subject, other, "Other Person", "other")
		for index, shape in enumerate(self.MALFORMED_HISTORIES):
			for record in records:
				with self.subTest(shape=index, doctype=record.doctype):
					self.assert_deletion_asks_for_repair(
						issuer, subject, record, self.named_history(shape, current.name)
					)
		# An odd value in a well-formed entry does not stop the deletion.
		for minute, shape in enumerate(self.ODD_VALUE_HISTORIES, start=1):
			for record in records:
				self.insert_history(record, self.named_history(shape, current.name), minute)
		self.delete_account(issuer, subject)

	def test_account_deletion_asks_for_repair_of_a_malformed_history_found_by_the_link(self):
		# AJA-6786: a record and a child row link to the person now. Their histories are read in full, so
		# any malformed entry stops the deletion with the repair message, never with a Python error.
		issuer, subject, user = self.make_account()
		title = f"Synthetic Linked {subject}"
		current, _other = self.make_moved_pair(subject, user, title)
		records = self.make_records_of(subject, current, title, "own")
		for index, shape in enumerate(self.MALFORMED_HISTORIES):
			for record in records:
				with self.subTest(shape=index, doctype=record.doctype):
					self.assert_deletion_asks_for_repair(
						issuer, subject, record, self.named_history(shape, "note")
					)
		for minute, shape in enumerate(self.ODD_VALUE_HISTORIES, start=1):
			for record in records:
				self.insert_history(record, self.named_history(shape, title), minute)
		self.delete_account(issuer, subject)

	def test_account_deletion_reads_a_malformed_history_of_the_person_record_without_a_python_error(self):
		# AJA-6786 finding 3: the person's own record. An old or new name that is not a text is no name,
		# so it is skipped. A malformed entry stops the deletion with the repair message.
		issuer, subject, user = self.make_account()
		title = f"Synthetic Own {subject}"
		current, _other = self.make_moved_pair(subject, user, title)
		for index, shape in enumerate(self.MALFORMED_HISTORIES):
			with self.subTest(shape=index):
				self.assert_deletion_asks_for_repair(
					issuer, subject, current, self.named_history(shape, title)
				)
		for minute, shape in enumerate(self.ODD_VALUE_HISTORIES, start=1):
			self.insert_history(current, self.named_history(shape, title), minute)
		self.delete_account(issuer, subject)
		self.assertEqual(frappe.db.get_value("Employee", current.name, "employee_name"), "[REDACTED]")

	def test_account_deletion_keeps_a_composed_copy_that_belongs_to_the_next_employee(self):
		# AJA-6786 finding 4: the person is called "<next employee's name> for Design". A record moved to
		# the next employee. Its title for the activity "Design" is then the person's whole name, and it is
		# the next employee's valid title. It stays, in the record, in a child row and in the histories of
		# the next employee's time. The person's side of the move and a plain copied name are still cleaned.
		for show_title in (0, 1):
			with self.subTest(show_title=show_title):
				issuer, subject, user = self.make_account()
				short = f"Synthetic Alpha {subject}"
				title, draft = f"{short} for Design", f"{short} for Draft"
				current, other = self.make_moved_pair(subject, user, title, other_title=short)
				move = ["employee", title, short] if show_title else ["employee", current.name, other.name]
				kept_move = ["employee", "[REDACTED]", short] if show_title else move
				cost = self.make_activity_cost(f"{subject}-cost", other, short, title)
				# The next employee's title for the activity "Design for Review".
				longer = self.make_activity_cost(f"{subject}-longer", other, short, f"{title} for Review")
				stale = frappe.get_doc(
					doctype="Leave Application",
					name=f"{subject}-stale",
					employee=other.name,
					employee_name=title,
				)
				stale.db_insert()
				payroll = frappe.get_doc(doctype="Payroll Entry", name=f"{subject}-payroll", docstatus=1)
				payroll.db_insert()
				row = payroll.append("employees", {"employee": other.name, "employee_name": title})
				row.db_insert()
				gone = f"{subject}-gone"
				shown = {"employee": other.name, "employee_name": title}
				cases = (
					(
						cost,
						[move, ["title", f"{title} for Draft", title]],
						[kept_move, ["title", "[REDACTED]", title]],
					),
					(cost, [["title", title, draft]], None),
					(cost, [["title", draft, title]], None),
					(payroll, {"added": [["employees", {"name": row.name, **shown, "idx": 1}]]}, None),
					(
						payroll,
						{"row_changed": [["employees", 0, row.name, [["employee_name", title, draft]]]]},
						None,
					),
					(
						payroll,
						{"row_changed": [["employees", 1, gone, [["employee_name", draft, title]]]]},
						None,
					),
					(payroll, {"removed": [["employees", {"name": gone, **shown, "idx": 2}]]}, None),
				)
				versions = [
					(
						self.insert_history(record, history, minute),
						expected or history,
					)
					for minute, (record, history, expected) in enumerate(cases, start=1)
				]
				with (
					patch.object(frappe.get_meta("Employee"), "show_title_field_in_link", show_title),
					self.with_composed_name_copy("Payroll Employee Detail", "employee_name", " for "),
				):
					self.delete_account(issuer, subject)
				self.assertEqual(frappe.db.get_value("Employee", current.name, "employee_name"), "[REDACTED]")
				for record, expected in ((cost, title), (longer, f"{title} for Review")):
					with self.subTest(show_title=show_title, cell=f"record, {expected}"):
						self.assertEqual(
							frappe.db.get_value(
								"Activity Cost", record.name, ["employee", "employee_name", "title"]
							),
							(other.name, short, expected),
						)
				with self.subTest(show_title=show_title, cell="child row"):
					self.assertEqual(
						frappe.db.get_value(
							"Payroll Employee Detail", row.name, ["employee", "employee_name"]
						),
						(other.name, title),
					)
				with self.subTest(show_title=show_title, cell="plain copied name"):
					self.assertEqual(
						frappe.db.get_value("Leave Application", stale.name, ["employee", "employee_name"]),
						(other.name, "[REDACTED]"),
					)
				for index, (version, expected) in enumerate(versions):
					with self.subTest(show_title=show_title, cell=f"history {index}"):
						version.reload()
						history = json.loads(version.data)
						self.assertEqual(
							history if isinstance(expected, dict) else history["changed"], expected
						)

	def with_extra_name_copy(self, spec):
		get_hooks = frappe.get_hooks

		def extended(hook=None, *args, **kwargs):
			hook_value = get_hooks(hook, *args, **kwargs)
			if hook != "user_data_fields":
				return hook_value
			hook_value = deepcopy(hook_value)
			for ref in hook_value:
				if ref.get("doctype") == "Employee":
					ref.setdefault("linked_name_copies", []).append(spec)
			return hook_value

		return patch.object(frappe, "get_hooks", side_effect=extended)

	def test_account_deletion_without_employee_ignores_a_required_copy_field(self):
		# AJA-3150 finding 3: the scope check must not stop a user who has no employee record.
		issuer, subject, _user = self.make_account()
		meta = frappe.get_meta("Leave Application")
		self.assertTrue(meta.get_field("from_date").reqd)
		spec = {"doctype": "Leave Application", "link_field": "employee", "fields": ["from_date"]}
		with self.with_extra_name_copy(spec):
			outcome = self.delete_account(issuer, subject)
		self.assertEqual(outcome["status"], "Anonymized")

	def test_account_deletion_rejects_a_required_copy_field_when_a_row_is_written(self):
		issuer, subject, user = self.make_account()
		employee = frappe.get_doc(
			doctype="Employee", name=f"{subject}-employee", user_id=user, first_name="Synthetic"
		)
		employee.db_insert()
		application = frappe.get_doc(
			doctype="Leave Application",
			name=f"{subject}-leave",
			employee=employee.name,
			employee_name="Synthetic Employee",
			from_date="2026-01-01",
		)
		application.db_insert()
		spec = {"doctype": "Leave Application", "link_field": "employee", "fields": ["from_date"]}
		with self.with_extra_name_copy(spec), self.assertRaises(frappe.ValidationError):
			self.delete_account(issuer, subject)
		application.reload()
		self.assertEqual(str(application.from_date), "2026-01-01")

	def test_account_deletion_writes_a_distinct_value_into_a_unique_copy_field(self):
		# AJA-3150 finding 4: the same marker in every row would break a unique index.
		issuer, subject, user = self.make_account()
		employee = frappe.get_doc(
			doctype="Employee", name=f"{subject}-employee", user_id=user, first_name="Synthetic"
		)
		employee.db_insert()
		applications = []
		for index in range(2):
			application = frappe.get_doc(
				doctype="Leave Application",
				name=f"{subject}-leave-{index}",
				employee=employee.name,
				employee_name="Synthetic Employee",
			)
			application.db_insert()
			applications.append(application)
		field = frappe.get_meta("Leave Application").get_field("employee_name")
		with patch.object(field, "unique", 1):
			self.delete_account(issuer, subject)
		values = []
		for application in applications:
			application.reload()
			self.assertTrue(application.employee_name.startswith("[REDACTED]"), application.employee_name)
			self.assertNotIn("Synthetic", application.employee_name)
			values.append(application.employee_name)
		self.assertEqual(len(set(values)), 2, values)

	def test_account_deletion_of_an_employee_with_many_work_records(self):
		# AJA-3150 measurement: 500 records of one employee are cleaned in one deletion.
		issuer, subject, user = self.make_account()
		employee = frappe.get_doc(
			doctype="Employee", name=f"{subject}-employee", user_id=user, first_name="Synthetic"
		)
		employee.db_insert()
		count = 500
		for index in range(count):
			frappe.get_doc(
				doctype="Attendance",
				name=f"{subject}-attendance-{index}",
				employee=employee.name,
				employee_name="Synthetic Employee",
				docstatus=1,
			).db_insert()
		started = time.perf_counter()
		self.delete_account(issuer, subject)
		elapsed = time.perf_counter() - started
		print(f"AJA-3150 measurement: {count} Attendance records, deletion took {elapsed:.2f} s")
		self.assertEqual(
			frappe.db.count("Attendance", {"employee": employee.name, "employee_name": "[REDACTED]"}), count
		)


class LeaveRequestContextCleanupTest(TestCase):
	def test_cleanup_preserves_runner_flags(self):
		previous_flags = getattr(frappe.local, "flags", None)
		self.addCleanup(setattr, frappe.local, "flags", previous_flags)
		runner_flags = frappe._dict(in_test=True, mute_emails=True)
		frappe.local.flags = runner_flags

		case = LeaveRequestContextTest("test_no_employee_returns_null_values_and_sources")
		result = case.run()

		self.assertTrue(result.wasSuccessful(), (result.errors, result.failures))
		self.assertIs(frappe.local.flags, runner_flags)
		self.assertEqual(runner_flags, {"in_test": True, "mute_emails": True})


class LeaveRequestContextTest(TestCase):
	"""The request context exposes only the signed-in employee's data."""

	def setUp(self):
		from hrms_tr import api

		self.api = api
		previous_flags = getattr(frappe.local, "flags", None)
		frappe.local.flags = frappe._dict()
		self.addCleanup(setattr, frappe.local, "flags", previous_flags)
		self.fake = self.enterContext(patch.object(api, "frappe"))
		self.fake.session.user = "employee@example.test"
		self.fake.db.get_value.return_value = frappe._dict(
			name="EMP-SELF-0001", employee_name="Synthetic Employee"
		)
		self.fake.db.exists.return_value = "Annual Leave"
		self.fake.get_all.return_value = ["Annual Leave"]
		self.fake.PermissionError = frappe.PermissionError
		self.fake.get_attr.side_effect = frappe.get_attr
		self.enterContext(
			patch.object(frappe, "get_installed_apps", return_value=["frappe", "hrms", "hrms_tr"])
		)
		self.fake.throw.side_effect = raise_permission_error
		self.enterContext(patch.object(api, "_", side_effect=lambda message, **kwargs: message))
		self.enterContext(patch("frappe.utils.today", return_value="2026-11-26"))
		native = "hrms.hr.doctype.leave_application.leave_application"
		self.allocations = self.enterContext(patch(f"{native}.get_leave_allocation_records"))
		self.allocations.return_value = {"Annual Leave": {"total_leaves_allocated": 14}}
		self.balance = self.enterContext(patch(f"{native}.get_leave_balance_on", return_value=8.5))

	def test_context_returns_self_and_native_balance_with_sources(self):
		result = self.api.get_leave_request_context()
		self.assertEqual(
			result,
			{
				"employee": "EMP-SELF-0001",
				"employee_name": "Synthetic Employee",
				"leave_type": "Annual Leave",
				"leave_balance": 8.5,
				"sources": {
					"employee": "Employee",
					"employee_name": "Employee",
					"leave_type": "Leave Allocation",
					"leave_balance": "Leave Ledger Entry",
				},
			},
		)
		self.fake.db.get_value.assert_called_once_with(
			"Employee",
			{"user_id": "employee@example.test", "status": "Active"},
			["name", "employee_name"],
			as_dict=True,
		)
		self.fake.get_all.assert_called_once_with(
			"Leave Allocation",
			filters={
				"employee": "EMP-SELF-0001",
				"docstatus": 1,
				"from_date": ["<=", "2026-11-26"],
				"to_date": [">=", "2026-11-26"],
			},
			pluck="leave_type",
			distinct=True,
			order_by="leave_type",
			limit_page_length=2,
		)
		self.allocations.assert_called_once_with("EMP-SELF-0001", "2026-11-26", "Annual Leave")
		self.balance.assert_called_once_with("EMP-SELF-0001", "Annual Leave", "2026-11-26")
		self.fake.db.exists.assert_not_called()

	def test_single_allocated_type_does_not_require_an_annual_leave_record(self):
		self.fake.db.exists.return_value = None
		self.fake.get_all.return_value = ["Study Leave"]
		self.allocations.return_value = {"Study Leave": {"total_leaves_allocated": 5}}
		result = self.api.get_leave_request_context()
		self.assertEqual((result["leave_type"], result["leave_balance"]), ("Study Leave", 8.5))
		self.assertEqual(result["sources"]["leave_type"], "Leave Allocation")
		self.allocations.assert_called_once_with("EMP-SELF-0001", "2026-11-26", "Study Leave")
		self.balance.assert_called_once_with("EMP-SELF-0001", "Study Leave", "2026-11-26")

	def test_multiple_allocated_types_return_no_type_or_balance(self):
		self.fake.get_all.return_value = ["Annual Leave", "Study Leave"]
		self.allocations.return_value = {
			"Annual Leave": {"total_leaves_allocated": 14},
			"Study Leave": {"total_leaves_allocated": 5},
		}
		result = self.api.get_leave_request_context()
		for key in ("leave_type", "leave_balance"):
			self.assertIsNone(result[key])
			self.assertIsNone(result["sources"][key])
		self.balance.assert_not_called()
		self.allocations.assert_not_called()

	def test_no_employee_returns_null_values_and_sources(self):
		self.fake.db.get_value.return_value = None
		result = self.api.get_leave_request_context()
		fields = ("employee", "employee_name", "leave_type", "leave_balance")
		self.assertEqual({key: result[key] for key in fields}, dict.fromkeys(fields))
		self.assertEqual(result["sources"], dict.fromkeys(fields))
		self.allocations.assert_not_called()
		self.balance.assert_not_called()
		self.fake.get_all.assert_not_called()

	def test_missing_display_name_has_no_invented_value_or_source(self):
		self.fake.db.get_value.return_value.employee_name = None
		result = self.api.get_leave_request_context()
		self.assertIsNone(result["employee_name"])
		self.assertIsNone(result["sources"]["employee_name"])
		self.assertEqual(result["employee"], "EMP-SELF-0001")

	def test_requested_leave_type_uses_its_native_balance(self):
		self.fake.db.exists.return_value = "Study Leave"
		self.allocations.return_value = {"Study Leave": {"total_leaves_allocated": 5}}
		self.balance.return_value = 2.5
		result = self.api.get_leave_request_context(leave_type="Study Leave")
		self.assertEqual((result["leave_type"], result["leave_balance"]), ("Study Leave", 2.5))
		self.assertEqual(result["sources"]["leave_type"], "Leave Type")
		self.fake.db.exists.assert_called_once_with("Leave Type", "Study Leave")
		self.fake.get_all.assert_not_called()
		self.allocations.assert_called_once_with("EMP-SELF-0001", "2026-11-26", "Study Leave")
		self.balance.assert_called_once_with("EMP-SELF-0001", "Study Leave", "2026-11-26")

	def test_missing_leave_type_returns_null_type_and_balance(self):
		self.fake.db.exists.return_value = None
		result = self.api.get_leave_request_context(leave_type="Missing Leave")
		for key in ("leave_type", "leave_balance"):
			self.assertIsNone(result[key])
			self.assertIsNone(result["sources"][key])
		self.allocations.assert_not_called()
		self.balance.assert_not_called()

	def test_missing_allocation_does_not_invent_a_zero_balance(self):
		self.fake.get_all.return_value = []
		self.allocations.return_value = {}
		result = self.api.get_leave_request_context()
		for key in ("leave_type", "leave_balance"):
			self.assertIsNone(result[key])
			self.assertIsNone(result["sources"][key])
		self.balance.assert_not_called()
		self.allocations.assert_not_called()

	def test_ledger_adjustment_without_allocation_does_not_select_a_type(self):
		self.fake.get_all.return_value = []
		self.allocations.return_value = {"Study Leave": {"total_leaves_allocated": 5}}
		result = self.api.get_leave_request_context()
		for key in ("leave_type", "leave_balance"):
			self.assertIsNone(result[key])
			self.assertIsNone(result["sources"][key])
		self.allocations.assert_not_called()
		self.balance.assert_not_called()

	def test_requested_type_without_allocation_preserves_type_and_null_balance(self):
		self.allocations.return_value = {}
		result = self.api.get_leave_request_context(leave_type="Annual Leave")
		self.assertEqual(result["leave_type"], "Annual Leave")
		self.assertEqual(result["sources"]["leave_type"], "Leave Type")
		self.assertIsNone(result["leave_balance"])
		self.assertIsNone(result["sources"]["leave_balance"])
		self.balance.assert_not_called()

	def test_real_zero_balance_is_preserved(self):
		self.balance.return_value = 0
		result = self.api.get_leave_request_context()
		self.assertEqual(result["leave_balance"], 0)
		self.assertEqual(result["sources"]["leave_balance"], "Leave Ledger Entry")

	def test_native_missing_balance_has_no_source(self):
		self.balance.return_value = None
		result = self.api.get_leave_request_context()
		self.assertIsNone(result["leave_balance"])
		self.assertIsNone(result["sources"]["leave_balance"])

	def test_native_permission_error_is_not_hidden(self):
		self.balance.side_effect = frappe.PermissionError("Denied")
		with self.assertRaises(frappe.PermissionError):
			self.api.get_leave_request_context()

	def test_get_leave_request_context_foreign_data_denied(self):
		# Frappe discards unsupported arguments. Neither identifier may select another employee.
		allocations_by_employee = {
			"EMP-SELF-0001": ["Study Leave"],
			"EMP-FOREIGN-0001": ["Foreign Leave"],
		}
		self.fake.get_all.side_effect = lambda doctype, **kwargs: allocations_by_employee[
			kwargs["filters"]["employee"]
		]
		self.allocations.return_value = {"Study Leave": {"total_leaves_allocated": 5}}
		result = frappe.call(
			self.api.get_leave_request_context, employee="EMP-FOREIGN-0001", user="other@example.test"
		)
		self.assertEqual(result["employee"], "EMP-SELF-0001")
		self.assertEqual(result["leave_type"], "Study Leave")
		self.assertEqual(result["sources"]["leave_type"], "Leave Allocation")
		self.allocations.assert_called_once_with("EMP-SELF-0001", "2026-11-26", "Study Leave")
		self.assertEqual(self.fake.db.get_value.call_args.args[1]["user_id"], "employee@example.test")
		self.assertEqual(self.balance.call_args.args[0], "EMP-SELF-0001")

	def test_get_leave_request_context_guest_denied(self):
		with (
			patch.object(frappe, "session", {"user": "Guest"}),
			patch.object(frappe, "response", {}),
			patch.object(frappe, "_", side_effect=lambda message: message),
			patch.object(frappe, "throw", side_effect=raise_permission_error),
		):
			with self.assertRaises(frappe.PermissionError):
				frappe.is_whitelisted(self.api.get_leave_request_context)
		self.fake.db.get_value.assert_not_called()

	def test_guest_cannot_call_context_internally(self):
		self.fake.session.user = "Guest"
		with self.assertRaises(frappe.PermissionError):
			self.api.get_leave_request_context()
		self.fake.db.get_value.assert_not_called()

	def test_http_post_is_rejected_before_reading_data(self):
		from types import SimpleNamespace

		from frappe.handler import is_valid_http_method

		with (
			patch.object(frappe.local, "request", SimpleNamespace(method="POST"), create=True),
			patch.object(frappe, "throw_permission_error", side_effect=frappe.PermissionError),
		):
			with self.assertRaises(frappe.PermissionError):
				is_valid_http_method(self.api.get_leave_request_context)
		self.fake.db.get_value.assert_not_called()
		self.assertEqual(
			frappe.allowed_http_methods_for_whitelisted_func[self.api.get_leave_request_context], ["GET"]
		)

	def test_invalid_leave_type_is_rejected_before_lookup(self):
		from types import SimpleNamespace

		with (
			patch.object(frappe.local, "request", SimpleNamespace(method="GET"), create=True),
			patch.object(frappe, "_", side_effect=lambda message, *args, **kwargs: message),
		):
			for value in ("", "x" * 141, {"name": "Annual Leave"}, ["Annual Leave"]):
				with self.subTest(value=value), self.assertRaises(frappe.FrappeTypeError):
					self.api.get_leave_request_context(leave_type=value)
		self.fake.db.get_value.assert_not_called()

	def test_http_get_accepts_the_typed_query(self):
		from types import SimpleNamespace

		from frappe.handler import is_valid_http_method

		with patch.object(frappe.local, "request", SimpleNamespace(method="GET"), create=True):
			is_valid_http_method(self.api.get_leave_request_context)
			result = self.api.get_leave_request_context(leave_type="Annual Leave")
		self.assertEqual(result["leave_balance"], 8.5)
