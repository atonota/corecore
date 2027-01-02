# SPDX-License-Identifier: MIT
"""Team occupancy verification from ERPNext tasks, timesheets and country work calendars (CC-P443)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date, time, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from platform_core.ai.employee_monitoring import EmployeeMonitoring
from platform_core.privacy.masking import mask_text
from platform_core.sdk.business_documents import MAX_TEXT, BusinessDocumentRequestError
from platform_core.sdk.work_calendar import (
	HOLIDAY,
	FrappeCalendarStore,
	MissingWorkCalendarError,
	WorkCalendarError,
	WorkCalendarService,
)

from erpnext_bridge.gateway import ErpnextDocumentGateway

COMPANY_DOCTYPE, EMPLOYEE_DOCTYPE, PROJECT_DOCTYPE = "Company", "Employee", "Project"
TASK_DOCTYPE, TIMESHEET_DOCTYPE, TODO_DOCTYPE = "Task", "Timesheet", "ToDo"
LEAVE_DOCTYPE, SHIFT_ASSIGNMENT_DOCTYPE, SHIFT_TYPE_DOCTYPE = "Leave Application", "Shift Assignment", "Shift Type"
MANAGER_ROLES = frozenset({"System Manager", "Tenant Admin", "Projects Manager", "HR Manager"})
INACTIVE_TASK_STATUSES = ("Cancelled", "Template", "Completed")
DEFAULT_DAILY_HOURS, TWO_PLACES, FOUR_PLACES = Decimal("8.00"), Decimal("0.01"), Decimal("0.0001")
MAX_SPAN_DAYS, MAX_RECORDS = 93, 500


def _clean_text(raw: object, label: str, *, required: bool = True) -> str | None:
	if raw in (None, "") and not required:
		return None
	if not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > MAX_TEXT:
		raise BusinessDocumentRequestError(f"The {label} field must be text of 1 to {MAX_TEXT} characters.")
	return raw.strip()


def _clean_date(raw: object, label: str) -> date:
	if isinstance(raw, str):
		try:
			return date.fromisoformat(raw.strip())
		except ValueError:
			pass
	raise BusinessDocumentRequestError(f"The {label} field must be an ISO date such as 2027-10-25.")


def _as_optional_date(raw: object) -> date | None:
	if raw in (None, ""):
		return None
	if isinstance(raw, date):
		return raw
	try:
		return date.fromisoformat(str(raw).strip()[:10])
	except ValueError:
		return None


def _positive_hours(raw: object) -> Decimal | None:
	if raw in (None, "") or isinstance(raw, bool):
		return None
	try:
		parsed = Decimal(str(raw).strip())
	except InvalidOperation:
		return None
	return parsed if parsed.is_finite() and parsed > 0 else None


def _fmt_hours(amount: Decimal) -> str:
	return str(amount.quantize(TWO_PLACES, rounding=ROUND_HALF_UP))


def _time_seconds(raw: object) -> int | None:
	if isinstance(raw, timedelta):
		return int(raw.total_seconds()) % 86400
	if isinstance(raw, time):
		return raw.hour * 3600 + raw.minute * 60 + raw.second
	if isinstance(raw, str) and ":" in raw:
		parts = [int(p) for p in raw.strip().split(":")[:3]]
		parts.extend([0] * (3 - len(parts)))
		return parts[0] * 3600 + parts[1] * 60 + parts[2]
	return None


class TeamOccupancyService:
	"""Verify team workload against country work calendars without scoring employees."""

	def __init__(
		self,
		frappe_module=None,
		gateway: ErpnextDocumentGateway | None = None,
		calendar_service: WorkCalendarService | None = None,
		monitoring: EmployeeMonitoring | None = None,
	) -> None:
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module
		self._gateway = gateway or ErpnextDocumentGateway(frappe_module=frappe_module)
		self._calendar = calendar_service or WorkCalendarService(FrappeCalendarStore())
		self._injected_monitoring = monitoring

	def _refusal(self) -> str:
		return self._frappe._("You do not have permission to verify team occupancy.")

	def _require_user(self) -> str:
		user = getattr(getattr(self._frappe, "session", None), "user", None)
		if not isinstance(user, str) or not user.strip() or user.strip() == "Guest":
			raise self._frappe.PermissionError(self._refusal())
		return user.strip()

	def _get_doc_or_deny(self, doctype: str, name: str):
		does_not_exist = getattr(self._frappe, "DoesNotExistError", LookupError)
		try:
			doc = self._frappe.get_doc(doctype, name)
		except does_not_exist as missing:
			raise self._frappe.PermissionError(self._refusal()) from missing
		if not self._frappe.has_permission(doctype, "read", doc=doc, throw=False):
			raise self._frappe.PermissionError(self._refusal())
		return doc

	def _monitoring_policy(self) -> EmployeeMonitoring | None:
		if self._injected_monitoring is not None:
			return self._injected_monitoring
		conf = getattr(self._frappe, "conf", None)
		raw = conf.get("employee_monitoring") if hasattr(conf, "get") else None
		if raw is None:
			return None
		from frappe.utils.password import get_encryption_key

		site = getattr(getattr(self._frappe, "local", None), "site", None) or ""
		return EmployeeMonitoring(raw, str(site), get_encryption_key)

	def _hrms_open(self) -> bool:
		if "hrms" not in set(self._frappe.get_installed_apps() or ()):
			return False
		conf = getattr(self._frappe, "conf", None)
		site_conf = conf if hasattr(conf, "get") else {}
		closed = site_conf.get("closed_app_modules")
		if closed is not None and (not isinstance(closed, list) or "hrms" in closed):
			return False
		managed = site_conf.get("platform_subscriptions")
		if isinstance(managed, Mapping) and "hrms" in managed:
			from platform_core import subscription

			return bool(subscription.module_endpoints_open("hrms"))
		return True

	def _load_hr_shifts(self, company: str) -> tuple[bool, dict[str, list[tuple[date | None, date | None, Decimal]]]]:
		frappe = self._frappe
		if (
			not self._hrms_open()
			or not frappe.db.exists("DocType", SHIFT_ASSIGNMENT_DOCTYPE)
			or not frappe.db.exists("DocType", SHIFT_TYPE_DOCTYPE)
			or not frappe.has_permission(SHIFT_ASSIGNMENT_DOCTYPE, "read", throw=False, ignore_share_permissions=True)
			or not frappe.has_permission(SHIFT_TYPE_DOCTYPE, "read", throw=False, ignore_share_permissions=True)
		):
			return False, {}
		shift_durations: dict[str, Decimal] = {}
		by_employee: dict[str, list[tuple[date | None, date | None, Decimal]]] = {}
		rows = frappe.get_list(
			SHIFT_ASSIGNMENT_DOCTYPE,
			filters={"company": company, "docstatus": 1, "status": "Active"},
			fields=["name", "employee", "shift_type", "start_date", "end_date"],
			limit_page_length=MAX_RECORDS,
		)
		does_not_exist = getattr(frappe, "DoesNotExistError", LookupError)
		for row in rows or ():
			shift_name, emp_name = row.get("shift_type"), row.get("employee")
			if not shift_name or not emp_name:
				continue
			if shift_name not in shift_durations:
				try:
					shift_doc = frappe.get_doc(SHIFT_TYPE_DOCTYPE, shift_name)
				except does_not_exist:
					continue
				if not frappe.has_permission(SHIFT_TYPE_DOCTYPE, "read", doc=shift_doc, throw=False):
					continue
				start_s, end_s = _time_seconds(shift_doc.get("start_time")), _time_seconds(shift_doc.get("end_time"))
				seconds = ((end_s - start_s) % 86400) if (start_s is not None and end_s is not None) else 0
				shift_durations[shift_name] = (Decimal(seconds) / Decimal(3600)) if seconds > 0 else DEFAULT_DAILY_HOURS
			by_employee.setdefault(emp_name, []).append(
				(_as_optional_date(row.get("start_date")), _as_optional_date(row.get("end_date")), shift_durations[shift_name])
			)
		return True, by_employee

	def _load_hr_leaves(self, company: str, start: date, end: date) -> tuple[bool, dict[str, list[dict]]]:
		frappe = self._frappe
		if (
			not self._hrms_open()
			or not frappe.db.exists("DocType", LEAVE_DOCTYPE)
			or not frappe.has_permission(LEAVE_DOCTYPE, "read", throw=False, ignore_share_permissions=True)
		):
			return False, {}
		rows = frappe.get_list(
			LEAVE_DOCTYPE,
			filters={"company": company, "docstatus": 1, "status": "Approved", "from_date": ["<=", end.isoformat()], "to_date": [">=", start.isoformat()]},
			fields=["name", "employee", "from_date", "to_date", "half_day", "half_day_date"],
			limit_page_length=MAX_RECORDS,
		)
		by_employee: dict[str, list[dict]] = {}
		for row in rows or ():
			if row.get("employee"):
				by_employee.setdefault(row["employee"], []).append(row)
		return True, by_employee

	def _business_days_between(self, country: str, start: date, end: date) -> int:
		count, cursor = 0, start
		while cursor <= end:
			if self._calendar.calendar(country, cursor.year).is_business_day(cursor):
				count += 1
			cursor += timedelta(days=1)
		return count

	def verify_team_occupancy(
		self, *, company: str, from_date: str, to_date: str, employee: str | None = None, project: str | None = None
	) -> dict:
		"""Verify team occupancy for `company` in `[from_date, to_date]`."""
		frappe = self._frappe
		session_user = self._require_user()
		self._gateway.require_erpnext("team_occupancy")

		clean_company = _clean_text(company, "company")
		start, end = _clean_date(from_date, "from_date"), _clean_date(to_date, "to_date")
		if start > end or (end - start).days >= MAX_SPAN_DAYS:
			raise BusinessDocumentRequestError(f"The date window must span between 1 and {MAX_SPAN_DAYS} days.")
		clean_employee = _clean_text(employee, "employee", required=False)
		clean_project = _clean_text(project, "project", required=False)

		company_doc = self._get_doc_or_deny(COMPANY_DOCTYPE, clean_company)
		country = _clean_text(company_doc.get("country"), "country")
		for doctype in (EMPLOYEE_DOCTYPE, TASK_DOCTYPE, TIMESHEET_DOCTYPE):
			if not frappe.has_permission(doctype, "read", throw=False, ignore_share_permissions=True):
				raise frappe.PermissionError(self._refusal())
		if clean_project is not None and self._get_doc_or_deny(PROJECT_DOCTYPE, clean_project).get("company") != clean_company:
			raise frappe.PermissionError(self._refusal())

		is_manager = bool(set(frappe.get_roles(session_user)) & MANAGER_ROLES)
		if not is_manager and clean_employee is None:
			raise frappe.PermissionError(self._refusal())

		caller_emp_rows = frappe.get_list(
			EMPLOYEE_DOCTYPE, filters={"company": clean_company, "user_id": session_user, "status": "Active"}, fields=["name"], limit_page_length=5
		)
		caller_emp_ids = {row["name"] for row in (caller_emp_rows or ()) if row.get("name")}
		emp_filters: dict[str, object] = {"company": clean_company, "status": "Active"}
		if clean_employee is not None:
			target_doc = self._get_doc_or_deny(EMPLOYEE_DOCTYPE, clean_employee)
			if target_doc.get("company") != clean_company or (
				not is_manager and target_doc.get("user_id") != session_user and target_doc.get("reports_to") not in caller_emp_ids
			):
				raise frappe.PermissionError(self._refusal())
			emp_filters["name"] = clean_employee

		emp_rows = frappe.get_list(
			EMPLOYEE_DOCTYPE, filters=emp_filters, fields=["name", "company", "user_id", "reports_to"], limit_page_length=MAX_RECORDS
		)
		try:
			days: list[tuple[date, bool, bool]] = []
			cursor = start
			while cursor <= end:
				cal = self._calendar.calendar(country, cursor.year)
				pub_holiday = any(ex.day == cursor and ex.kind == HOLIDAY for ex in cal.exceptions) and cursor.weekday() in cal.working_weekdays
				days.append((cursor, cal.is_business_day(cursor), pub_holiday))
				cursor += timedelta(days=1)
		except (MissingWorkCalendarError, WorkCalendarError) as cal_err:
			raise BusinessDocumentRequestError(str(cal_err)) from cal_err

		default_daily = DEFAULT_DAILY_HOURS
		if self._hrms_open() and frappe.db.exists("DocType", "HR Settings") and frappe.has_permission("HR Settings", "read", throw=False):
			configured = _positive_hours(frappe.db.get_single_value("HR Settings", "standard_working_hours"))
			if configured is not None and configured <= Decimal("24"):
				default_daily = configured

		hr_shift_applied, shifts_by_emp = self._load_hr_shifts(clean_company)
		hr_leave_applied, leaves_by_emp = self._load_hr_leaves(clean_company, start, end)

		project_companies: dict[str, str] = {}
		if frappe.has_permission(PROJECT_DOCTYPE, "read", throw=False, ignore_share_permissions=True):
			for proj in frappe.get_list(PROJECT_DOCTYPE, filters={"company": clean_company}, fields=["name", "company"], limit_page_length=MAX_RECORDS) or ():
				project_companies[proj["name"]] = proj["company"]

		all_task_rows = list(frappe.get_list(TASK_DOCTYPE, filters={"company": clean_company}, fields=["name", "status"], limit_page_length=MAX_RECORDS) or ())
		if project_companies:
			seen_tasks = {row["name"] for row in all_task_rows}
			for extra in frappe.get_list(TASK_DOCTYPE, filters={"project": ["in", sorted(project_companies)]}, fields=["name", "status"], limit_page_length=MAX_RECORDS) or ():
				if extra["name"] not in seen_tasks:
					seen_tasks.add(extra["name"])
					all_task_rows.append(extra)
		task_status = {row["name"]: row.get("status") for row in all_task_rows}

		assignees_by_task: dict[str, set[str]] = {}
		for row in frappe.get_list(TODO_DOCTYPE, filters={"reference_type": TASK_DOCTYPE, "status": "Open"}, fields=["reference_name", "allocated_to"], limit_page_length=MAX_RECORDS) or ():
			if row.get("reference_name") and row.get("allocated_to"):
				assignees_by_task.setdefault(row["reference_name"], set()).add(row["allocated_to"])

		tasks_by_user: dict[str, list[object]] = {}
		for row in all_task_rows:
			if row.get("status") in INACTIVE_TASK_STATUSES:
				continue
			task_doc = frappe.get_doc(TASK_DOCTYPE, row["name"])
			task_comp = task_doc.get("company") or project_companies.get(task_doc.get("project") or "")
			if int(task_doc.get("is_group") or 0) or task_comp != clean_company:
				continue
			if (clean_project is not None and task_doc.get("project") != clean_project) or not frappe.has_permission(TASK_DOCTYPE, "read", doc=task_doc, throw=False):
				continue
			t_start, t_end = _as_optional_date(task_doc.get("exp_start_date")), _as_optional_date(task_doc.get("exp_end_date"))
			if (t_start and t_start > end) or (t_end and t_end < start):
				continue
			assigned_users = set(assignees_by_task.get(row["name"], set()))
			raw_assign = task_doc.get("_assign")
			if isinstance(raw_assign, str) and raw_assign.strip().startswith("["):
				try:
					assigned_users.update(u for u in json.loads(raw_assign) if isinstance(u, str) and u)
				except ValueError:
					pass
			for assigned_user in assigned_users:
				tasks_by_user.setdefault(assigned_user, []).append(task_doc)

		logged_by_emp_task: dict[tuple[str, str], Decimal] = {}
		logged_by_emp: dict[str, Decimal] = {}
		for ts_row in frappe.get_list(TIMESHEET_DOCTYPE, filters={"company": clean_company, "docstatus": 1}, fields=["name"], limit_page_length=MAX_RECORDS) or ():
			ts_doc = frappe.get_doc(TIMESHEET_DOCTYPE, ts_row["name"])
			if ts_doc.get("company") != clean_company or not frappe.has_permission(TIMESHEET_DOCTYPE, "read", doc=ts_doc, throw=False):
				continue
			emp_id = ts_doc.get("employee")
			for log in ts_doc.get("time_logs") or ():
				if clean_project is not None and log.get("project") != clean_project:
					continue
				log_day = _as_optional_date(log.get("from_time")) or _as_optional_date(ts_doc.get("start_date"))
				if log_day and not (start <= log_day <= end):
					continue
				hrs = _positive_hours(log.get("hours"))
				if hrs is not None and emp_id:
					logged_by_emp[emp_id] = logged_by_emp.get(emp_id, Decimal("0")) + hrs
					if log.get("task"):
						pair = (emp_id, log.get("task"))
						logged_by_emp_task[pair] = logged_by_emp_task.get(pair, Decimal("0")) + hrs

		monitoring = self._monitoring_policy()
		members: list[dict[str, object]] = []
		any_incomplete = False

		for emp_row in sorted(emp_rows or (), key=lambda entry: str(entry.get("name") or "")):
			emp_id, emp_user = str(emp_row["name"]), str(emp_row.get("user_id") or "").strip()
			display_emp, display_user = emp_id, (emp_user or None)
			if monitoring is not None and emp_user != session_user:
				counter = monitoring.counter(emp_user, "team_occupancy") if emp_user else None
				if counter is None or counter[1] != emp_user:
					if clean_employee is not None:
						raise frappe.PermissionError(self._refusal())
					if counter is None:
						continue
					display_emp = display_user = counter[1]

			avail = holiday_hrs = leave_hrs = Decimal("0")
			workday_count = holiday_count = 0
			for day, is_workday, is_pub_holiday in days:
				day_hours = next(
					(s_hrs for s_start, s_end, s_hrs in shifts_by_emp.get(emp_id, ()) if (s_start is None or s_start <= day) and (s_end is None or day <= s_end)),
					default_daily,
				)
				if is_pub_holiday:
					holiday_count += 1
					holiday_hrs += day_hours
				if not is_workday:
					continue
				workday_count += 1
				day_leave = Decimal("0")
				for lv in leaves_by_emp.get(emp_id, ()):
					lv_start, lv_end = _as_optional_date(lv.get("from_date")), _as_optional_date(lv.get("to_date"))
					if lv_start and lv_end and lv_start <= day <= lv_end:
						half_date = _as_optional_date(lv.get("half_day_date"))
						is_half = bool(int(lv.get("half_day") or 0)) and (half_date is None or half_date == day)
						day_leave += (day_hours / Decimal("2")) if is_half else day_hours
				day_leave = min(day_leave, day_hours)
				leave_hrs += day_leave
				avail += day_hours - day_leave

			estimated, unestimated, known_assigned = [], [], Decimal("0")
			for task_doc in tasks_by_user.get(emp_user, ()) if emp_user else ():
				t_name = str(task_doc.get("name"))
				deps = [str(dep.get("task")) for dep in (task_doc.get("depends_on") or ()) if dep.get("task")]
				blocked_by = [dep for dep in deps if task_status.get(dep) not in (None, "Completed")]
				base_task = {
					"task": t_name, "subject": mask_text(str(task_doc.get("subject") or "")), "project": task_doc.get("project"),
					"logged_hours": _fmt_hours(logged_by_emp_task.get((emp_id, t_name), Decimal("0"))), "depends_on": deps, "blocked_by": blocked_by,
				}
				expected = _positive_hours(task_doc.get("expected_time"))
				if expected is None:
					unestimated.append({**base_task, "expected_hours": None, "reason": "missing_expected_time"})
					continue
				t_start, t_end = _as_optional_date(task_doc.get("exp_start_date")), _as_optional_date(task_doc.get("exp_end_date"))
				allocated = expected
				if t_start and t_end and t_start <= t_end and (t_start < start or t_end > end):
					total_bd = self._business_days_between(country, t_start, t_end)
					if total_bd > 0:
						allocated = expected * Decimal(self._business_days_between(country, max(t_start, start), min(t_end, end))) / Decimal(total_bd)
				known_assigned += allocated
				estimated.append({**base_task, "expected_hours": _fmt_hours(allocated)})

			member_incomplete = bool(unestimated)
			any_incomplete = any_incomplete or member_incomplete
			if member_incomplete:
				m_status, missing_fields, assigned_out, ratio_out = "incomplete", ["missing_task_duration"], None, None
			elif avail == 0:
				m_status, missing_fields = "no_working_hours", []
				assigned_out, ratio_out = _fmt_hours(known_assigned), ("0.0000" if known_assigned == 0 else None)
			else:
				m_status, missing_fields, assigned_out = "complete", [], _fmt_hours(known_assigned)
				ratio_out = str((known_assigned / avail).quantize(FOUR_PLACES, rounding=ROUND_HALF_UP))

			members.append({
				"employee": display_emp, "user": display_user, "status": m_status, "incomplete": member_incomplete,
				"missing_information": missing_fields, "business_days": workday_count, "holiday_days": holiday_count,
				"holiday_hours": _fmt_hours(holiday_hrs), "leave_hours": _fmt_hours(leave_hrs), "available_hours": _fmt_hours(avail),
				"assigned_hours": assigned_out, "known_assigned_hours": _fmt_hours(known_assigned),
				"logged_hours": _fmt_hours(logged_by_emp.get(emp_id, Decimal("0"))), "occupancy_ratio": ratio_out,
				"estimated_tasks": estimated, "unestimated_tasks": unestimated,
			})

		headers = getattr(getattr(frappe, "local", None), "response_headers", None)
		if hasattr(headers, "update"):
			headers.update({"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
		return {
			"company": clean_company, "country": country,
			"period": {"from_date": start.isoformat(), "to_date": end.isoformat()},
			"project": clean_project, "status": "incomplete" if any_incomplete else "complete",
			"incomplete": any_incomplete, "missing_information": ["missing_task_duration"] if any_incomplete else [],
			"hr_leave_applied": hr_leave_applied, "hr_shift_applied": hr_shift_applied, "members": members,
		}
