# SPDX-License-Identifier: MIT
"""CC-P698 (HYB-LOG03): pure domain port and rules for Pick List warehouse, batch and serial traces."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


class PickListDomainError(ValueError):
	"""Domain rule violation while tracing or completing a Pick List."""

	def __init__(self, message: str, *, reason: str) -> None:
		"""Store the English message source and a stable machine-readable reason code."""
		super().__init__(message)
		self.reason = reason


class SerialWarehouseMismatchError(PickListDomainError):
	"""A serial number or serial-and-batch bundle belongs to another warehouse or fails serial rules."""


class StalePickListVersionError(PickListDomainError):
	"""The Pick List version changed after the caller opened it."""


@dataclass(frozen=True, slots=True)
class WarehouseTrace:
	"""Real Warehouse record mapped to a Pick List row."""

	name: str
	company: str
	warehouse_name: str
	is_group: bool = False
	is_rejected: bool = False


@dataclass(frozen=True, slots=True)
class BatchTrace:
	"""Real Batch record mapped to a Pick List row."""

	name: str
	item_code: str
	expiry_date: str | None = None
	disabled: bool = False


@dataclass(frozen=True, slots=True)
class SerialTrace:
	"""Real Serial No record mapped to a Pick List row."""

	name: str
	item_code: str
	warehouse: str | None
	company: str
	batch_no: str | None = None
	status: str = "Active"


@dataclass(frozen=True, slots=True)
class PickLineRecord:
	"""Normalized Pick List Item row loaded through the domain port."""

	row_id: str
	idx: int
	item_code: str
	warehouse: str
	qty: Decimal
	picked_qty: Decimal
	has_serial_no: bool = False
	has_batch_no: bool = False
	batch_nos: tuple[str, ...] = ()
	serial_nos: tuple[str, ...] = ()
	bundle_id: str | None = None
	bundle_warehouse: str | None = None


@dataclass(frozen=True, slots=True)
class PickListRecord:
	"""Normalized Pick List aggregate snapshot loaded through the domain port."""

	name: str
	company: str
	purpose: str
	status: str
	docstatus: int
	version: str
	scan_mode: bool = False
	lines: tuple[PickLineRecord, ...] = ()


class PickListPort(Protocol):
	"""Domain port for reading Pick List trace sources and submitting a verified Pick List."""

	def load_pick_list(self, name: str) -> PickListRecord:
		"""Load one Pick List snapshot with its rows and bundle references."""
		...

	def load_warehouses(self, names: tuple[str, ...]) -> Mapping[str, WarehouseTrace]:
		"""Load real Warehouse records by name."""
		...

	def load_batches(self, names: tuple[str, ...]) -> Mapping[str, BatchTrace]:
		"""Load real Batch records by name."""
		...

	def load_serials(self, names: tuple[str, ...]) -> Mapping[str, SerialTrace]:
		"""Load real Serial No records by name."""
		...

	def submit_pick_list(self, name: str, expected_version: str) -> PickListRecord:
		"""Submit the verified draft Pick List at `expected_version`."""
		...


def parse_serial_nos(raw: str | None) -> tuple[str, ...]:
	"""Split a newline- or comma-separated ERPNext serial_no string into trimmed serial names."""
	if not isinstance(raw, str) or not raw.strip():
		return ()
	tokens = [part.strip() for line in raw.splitlines() for part in line.split(",")]
	return tuple(token for token in tokens if token)


def _effective_qty(record: PickListRecord, line: PickLineRecord) -> Decimal:
	if line.picked_qty > 0 or record.scan_mode or record.docstatus == 1:
		return line.picked_qty
	return line.qty


def _evaluate_pick_list(name: str, port: PickListPort) -> tuple[PickListRecord, dict[str, object], PickListDomainError | None]:
	record = port.load_pick_list(name)
	wh_names = tuple(dict.fromkeys(wh for line in record.lines for wh in (line.warehouse, line.bundle_warehouse) if wh))
	serial_names = tuple(dict.fromkeys(sn for line in record.lines for sn in line.serial_nos if sn))
	warehouses = port.load_warehouses(wh_names)
	serials = port.load_serials(serial_names)
	batch_names = tuple(
		dict.fromkeys(
			[b for line in record.lines for b in line.batch_nos if b]
			+ [sn.batch_no for sn in serials.values() if sn.batch_no]
		)
	)
	batches = port.load_batches(batch_names)

	first_error: PickListDomainError | None = None
	seen_serials: set[str] = set()
	lines_out: list[dict[str, object]] = []

	def note_error(err: PickListDomainError) -> None:
		nonlocal first_error
		if first_error is None:
			first_error = err

	if not record.lines:
		note_error(PickListDomainError("Pick list has no item rows to complete.", reason="empty_pick_list"))

	for line in record.lines:
		wh = warehouses.get(line.warehouse)
		wh_ok = wh is not None and wh.company == record.company and not wh.is_group
		if not wh_ok:
			note_error(
				PickListDomainError(
					"Pick list row warehouse does not match the pick list company.",
					reason="invalid_warehouse",
				)
			)
		if line.bundle_warehouse and line.bundle_warehouse != line.warehouse:
			note_error(
				SerialWarehouseMismatchError(
					"Pick list row serial number belongs to another warehouse or is unavailable.",
					reason="serial_warehouse_mismatch",
				)
			)

		row_batch_ids = list(dict.fromkeys(line.batch_nos))
		serials_out: list[dict[str, object]] = []
		for sn_name in line.serial_nos:
			if sn_name in seen_serials:
				note_error(
					SerialWarehouseMismatchError(
						"Pick list contains a duplicate serial number.",
						reason="duplicate_serial_no",
					)
				)
			seen_serials.add(sn_name)
			sn = serials.get(sn_name)
			if sn is None:
				note_error(
					SerialWarehouseMismatchError(
						"Pick list row serial number belongs to another warehouse or is unavailable.",
						reason="serial_warehouse_mismatch",
					)
				)
				serials_out.append({"name": sn_name, "item_code": None, "warehouse": None, "company": None, "batch_no": None, "status": "Missing", "in_row_warehouse": False})
				continue
			if sn.batch_no and sn.batch_no not in row_batch_ids:
				row_batch_ids.append(sn.batch_no)
			in_wh = sn.warehouse == line.warehouse and sn.company == record.company and sn.item_code == line.item_code and sn.status == "Active"
			if not in_wh:
				note_error(
					SerialWarehouseMismatchError(
						"Pick list row serial number belongs to another warehouse or is unavailable.",
						reason="serial_warehouse_mismatch",
					)
				)
			serials_out.append(
				{
					"name": sn.name,
					"item_code": sn.item_code,
					"warehouse": sn.warehouse,
					"company": sn.company,
					"batch_no": sn.batch_no,
					"status": sn.status,
					"in_row_warehouse": in_wh,
				}
			)

		eff_qty = _effective_qty(record, line)
		if line.has_serial_no and (eff_qty <= 0 or eff_qty != int(eff_qty) or len(line.serial_nos) != int(eff_qty)):
			note_error(
				SerialWarehouseMismatchError(
					"Pick list serialized row quantity does not match selected serial numbers.",
					reason="serial_qty_mismatch",
				)
			)

		batches_out: list[dict[str, object]] = []
		if line.has_batch_no and not row_batch_ids:
			note_error(
				PickListDomainError(
					"Pick list row batch is missing, disabled or belongs to another item.",
					reason="invalid_batch",
				)
			)
		for b_name in row_batch_ids:
			batch = batches.get(b_name)
			batch_ok = batch is not None and batch.item_code == line.item_code and not batch.disabled
			if not batch_ok:
				note_error(
					PickListDomainError(
						"Pick list row batch is missing, disabled or belongs to another item.",
						reason="invalid_batch",
					)
				)
			batches_out.append(
				{
					"name": b_name,
					"item_code": batch.item_code if batch else None,
					"expiry_date": batch.expiry_date if batch else None,
					"disabled": batch.disabled if batch else True,
					"matched_item": batch_ok,
				}
			)

		lines_out.append(
			{
				"row_id": line.row_id,
				"idx": line.idx,
				"item_code": line.item_code,
				"warehouse": line.warehouse,
				"qty": str(line.qty),
				"picked_qty": str(line.picked_qty),
				"bundle_id": line.bundle_id,
				"bundle_warehouse": line.bundle_warehouse,
				"warehouse_source": (
					{
						"name": wh.name,
						"warehouse_name": wh.warehouse_name,
						"company": wh.company,
						"is_group": wh.is_group,
						"is_rejected": wh.is_rejected,
						"matched_company": wh.company == record.company,
					}
					if wh is not None
					else None
				),
				"batches": batches_out,
				"serial_nos": serials_out,
			}
		)

	payload: dict[str, object] = {
		"doctype": "Pick List",
		"name": record.name,
		"company": record.company,
		"purpose": record.purpose,
		"status": record.status,
		"docstatus": record.docstatus,
		"version": record.version,
		"completable": first_error is None and record.docstatus != 2,
		"lines": lines_out,
	}
	return record, payload, first_error


def trace_pick_list(name: str, port: PickListPort) -> dict[str, object]:
	"""Present a Pick List with real Warehouse, Batch and Serial No trace sources per row."""
	_record, payload, _error = _evaluate_pick_list(name, port)
	return payload


def complete_pick_list(name: str, expected_version: str, port: PickListPort) -> dict[str, object]:
	"""Verify row warehouse, batch and serial traces and submit the Pick List at `expected_version`."""
	record, payload, domain_error = _evaluate_pick_list(name, port)
	if str(expected_version).strip() != record.version:
		raise StalePickListVersionError(
			"The pick list changed after it was opened. Reload it and try again.",
			reason="stale_version",
		)
	if record.docstatus == 2:
		raise PickListDomainError("Cancelled pick lists cannot be completed.", reason="cancelled_pick_list")
	if domain_error is not None:
		raise domain_error
	if record.docstatus == 1:
		return {**payload, "replayed": True}
	port.submit_pick_list(name, expected_version)
	return {**trace_pick_list(name, port), "replayed": False}
