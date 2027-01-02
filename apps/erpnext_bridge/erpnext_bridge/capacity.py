# SPDX-License-Identifier: MIT
"""Production capacity verification from the ERPNext Workstation calendar (CC-P687)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

from erpnext_bridge.gateway import ErpnextDocumentGateway
from erpnext_bridge.occupancy import _as_optional_date, _clean_date, _clean_text, _fmt_hours, _positive_hours, _time_seconds
from platform_core.sdk.business_documents import BusinessDocumentRequestError

WORKSTATION_DOCTYPE, WORK_ORDER_DOCTYPE, HOLIDAY_LIST_DOCTYPE = "Workstation", "Work Order", "Holiday List"
CLOSED_ORDER_STATUSES = ("Cancelled", "Closed", "Completed", "Stopped")
MAX_SPAN_DAYS, MAX_RECORDS = 93, 500


def _as_datetime(raw: object) -> datetime | None:
	if isinstance(raw, datetime):
		return raw
	try:
		return datetime.fromisoformat(str(raw).strip()) if raw not in (None, "") else None
	except ValueError:
		return None


class WorkstationCapacityService:
	"""Compare Work Order operations with the holidays, working hours and capacity of one Workstation."""

	def __init__(self, frappe_module=None, gateway: ErpnextDocumentGateway | None = None) -> None:
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module
		self._gateway = gateway or ErpnextDocumentGateway(frappe_module=frappe_module)

	def _deny(self):
		return self._frappe.PermissionError(self._frappe._("You do not have permission to verify production capacity."))

	def _readable_doc(self, doctype: str, name: str):
		try:
			doc = self._frappe.get_doc(doctype, name)
		except getattr(self._frappe, "DoesNotExistError", LookupError) as missing:
			raise self._deny() from missing
		if not self._frappe.has_permission(doctype, "read", doc=doc, throw=False):
			raise self._deny()
		return doc

	def verify_workstation_capacity(
		self, *, company: str, workstation: str, from_date: str, to_date: str, production_plan: str | None = None
	) -> dict:
		"""Verify booked Work Order time on `workstation` in `[from_date, to_date]` against its own calendar."""
		frappe = self._frappe
		user = getattr(getattr(frappe, "session", None), "user", None)
		if not isinstance(user, str) or user.strip() in ("", "Guest"):
			raise self._deny()
		self._gateway.require_erpnext("workstation_capacity")
		clean_company, clean_ws = _clean_text(company, "company"), _clean_text(workstation, "workstation")
		clean_plan = _clean_text(production_plan, "production_plan", required=False)
		start, end = _clean_date(from_date, "from_date"), _clean_date(to_date, "to_date")
		if start > end or (end - start).days >= MAX_SPAN_DAYS:
			raise BusinessDocumentRequestError(f"The date window must span between 1 and {MAX_SPAN_DAYS} days.")
		company_doc = self._readable_doc("Company", clean_company)
		ws_doc = self._readable_doc(WORKSTATION_DOCTYPE, clean_ws)
		if not frappe.has_permission(WORK_ORDER_DOCTYPE, "read", throw=False, ignore_share_permissions=True):
			raise self._deny()

		missing: list[str] = []
		# ERPNext fills an empty Workstation holiday list from the company default in Workstation.before_insert.
		holiday_list = ws_doc.get("holiday_list") or company_doc.get("default_holiday_list")
		holidays: set[date] = set()
		if holiday_list:
			for row in self._readable_doc(HOLIDAY_LIST_DOCTYPE, holiday_list).get("holidays") or ():
				day = _as_optional_date(row.get("holiday_date"))
				if day is not None:
					holidays.add(day)
		else:
			missing.append("missing_holiday_list")
		slots = []
		for row in ws_doc.get("working_hours") or ():
			begin, finish = _time_seconds(row.get("start_time")), _time_seconds(row.get("end_time"))
			if int(row.get("enabled") or 0) and begin is not None and finish is not None and begin < finish:
				slots.append((begin, finish))
		if not slots:
			missing.append("missing_working_hours")
		capacity = max(1, int(ws_doc.get("production_capacity") or 1))
		daily_seconds = sum(finish - begin for begin, finish in slots)
		window = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
		working_days = [day for day in window if day not in holidays]

		filters: dict[str, object] = {"company": clean_company, "docstatus": ["<", 2]}
		if clean_plan is not None:
			filters["production_plan"] = clean_plan
		operations, unscheduled = [], []
		order_rows = frappe.get_list(WORK_ORDER_DOCTYPE, filters=filters, fields=["name", "status"], limit_page_length=MAX_RECORDS)
		for order_row in order_rows or ():
			if order_row.get("status") in CLOSED_ORDER_STATUSES:
				continue
			order = frappe.get_doc(WORK_ORDER_DOCTYPE, order_row["name"])
			if order.get("company") != clean_company or not frappe.has_permission(WORK_ORDER_DOCTYPE, "read", doc=order, throw=False):
				continue
			for op in order.get("operations") or ():
				if op.get("workstation") != clean_ws or op.get("status") == "Completed":
					continue
				base = {"work_order": order.get("name"), "production_plan": order.get("production_plan"), "operation": op.get("operation")}
				op_start, op_end = _as_datetime(op.get("planned_start_time")), _as_datetime(op.get("planned_end_time"))
				if op_start is None or op_end is None or op_end <= op_start:
					unscheduled.append({**base, "reason": "missing_planned_time"})
					continue
				if op_end.date() < start or op_start.date() > end:
					continue
				issues = ["holiday"] if any(op_start.date() + timedelta(days=n) in holidays for n in range((op_end.date() - op_start.date()).days + 1)) else []
				if slots and not (op_start.date() == op_end.date() and any(
					begin <= _time_seconds(op_start.time()) and _time_seconds(op_end.time()) <= finish for begin, finish in slots
				)):
					issues.append("outside_working_hours")
				minutes = _positive_hours(op.get("time_in_mins"))
				hours = minutes / 60 if minutes is not None else Decimal(int((op_end - op_start).total_seconds())) / 3600
				operations.append({**base, "start": op_start, "end": op_end, "hours": hours, "calendar_issues": issues})
		if unscheduled:
			missing.append("missing_planned_time")

		conflicts, seen = [], set()
		for op in sorted(operations, key=lambda entry: entry["start"]):
			running = [other for other in operations if other["start"] <= op["start"] < other["end"]]
			orders = sorted({str(other["work_order"]) for other in running})
			if len(running) > capacity and tuple(orders) not in seen:
				seen.add(tuple(orders))
				conflicts.append({"at": op["start"].isoformat(sep=" "), "work_orders": orders, "running_operations": len(running)})

		available = Decimal(daily_seconds * len(working_days) * capacity) / 3600
		booked = sum((op["hours"] for op in operations), Decimal("0"))
		status = "conflict" if conflicts else ("incomplete" if missing else "complete")
		return {
			"company": clean_company, "workstation": clean_ws, "production_plan": clean_plan, "status": status,
			"period": {"from_date": start.isoformat(), "to_date": end.isoformat()},
			"calendar": {
				"holiday_list": holiday_list, "holiday_dates": sorted(day.isoformat() for day in holidays if start <= day <= end),
				"working_hours": [{"start": f"{b // 3600:02d}:{b % 3600 // 60:02d}", "end": f"{f // 3600:02d}:{f % 3600 // 60:02d}"} for b, f in slots],
			},
			"production_capacity": capacity, "working_days": len(working_days),
			"available_hours": _fmt_hours(available), "booked_hours": _fmt_hours(booked),
			"missing_information": missing, "conflicts": conflicts, "unscheduled_operations": unscheduled,
			"operations": [
				{**op, "start": op["start"].isoformat(sep=" "), "end": op["end"].isoformat(sep=" "), "hours": _fmt_hours(op["hours"])}
				for op in operations
			],
		}

