# SPDX-License-Identifier: MIT
"""Plan and apply child table row additions, updates and deletions for a record save (CC-P378).

This module holds only the row logic. `platform_core.shell.record_edit` binds it to Frappe through
`RecordEditPort`, so the Frappe runtime, the 400 refusal and the version conflict error still come
from that module at call time (CC-P503).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

if TYPE_CHECKING:
	from platform_core.shell.record_field_rules import RecordGraphemeLengthGuard

TABLE_FIELDTYPES = {"Table", "Table MultiSelect"}


class RecordEditPort(Protocol):
	"""Frappe-bound helpers that `record_edit` supplies to the split row and field classes."""

	def runtime(self) -> Any:
		"""Return the active Frappe module."""

	def reject(self) -> None:
		"""Refuse the save request with the 400 answer."""

	def conflict_error(self) -> type[BaseException]:
		"""Return the version conflict error type."""

	def check_writable(self, doctype: str, user: str, values: dict[str, Any]) -> None:
		"""Refuse fields that the member may not write."""

	def version_guard(self) -> "ChildRowVersionGuard":
		"""Build the bound version guard."""


@dataclass(frozen=True, slots=True)
class SubmittedChildRow:
	"""One parsed child table row submitted with a record save request."""

	row_name: str | None
	row_version: str | None
	fields: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ChildRowAddition:
	"""Operation adding a brand-new child row at a 1-based position."""

	position: int
	fields: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ChildRowUpdate:
	"""Operation updating only the submitted writable fields of an owned child row."""

	row_name: str
	position: int
	fields: dict[str, Any]
	target_row: Any


@dataclass(frozen=True, slots=True)
class ChildRowDeletion:
	"""Operation removing an owned child row omitted from the submitted table rows."""

	row_name: str
	target_row: Any


@dataclass(frozen=True, slots=True)
class ChildTablePlan:
	"""Separated add, update and delete operations for one child table field."""

	fieldname: str
	child_doctype: str
	additions: tuple[ChildRowAddition, ...]
	updates: tuple[ChildRowUpdate, ...]
	deletions: tuple[ChildRowDeletion, ...]
	ordered_operations: tuple[ChildRowAddition | ChildRowUpdate, ...]


class ChildRowVersionGuard:
	"""Check version conflicts across both the parent record and its child table rows."""

	_port: ClassVar[RecordEditPort]

	def __init__(self, *, runtime: Any | None = None) -> None:
		self._runtime = runtime

	def _active_runtime(self) -> Any:
		return self._port.runtime() if self._runtime is None else self._runtime

	@staticmethod
	def _collect_children(meta: Any, doc: Any) -> list[Any]:
		get_children = getattr(doc, "get_all_children", None)
		if callable(get_children):
			return list(get_children() or ())
		collected: list[Any] = []
		doc_getter = getattr(doc, "get", None)
		for field in getattr(meta, "fields", ()):
			if getattr(field, "fieldtype", None) in TABLE_FIELDTYPES:
				rows = (
					doc_getter(field.fieldname)
					if callable(doc_getter)
					else getattr(doc, field.fieldname, None)
				)
				if rows:
					collected.extend(rows)
		return collected

	def effective_version(self, meta: Any, doc: Any) -> str:
		latest = str(doc.modified)
		for child_row in self._collect_children(meta, doc):
			row_modified = getattr(child_row, "modified", None)
			if row_modified is not None:
				row_stamp = str(row_modified)
				if row_stamp > latest:
					latest = row_stamp
		return latest

	def raise_conflict(self, doc: Any, current_version: str, message: str) -> None:
		active_runtime = self._active_runtime()
		conflict_error = self._port.conflict_error()
		local_ctx = getattr(active_runtime, "local", None)
		response_map = getattr(local_ctx, "response", None)
		if isinstance(response_map, dict):
			response_map["conflict"] = {
				"code": conflict_error.__name__,
				"doctype": doc.doctype,
				"name": doc.name,
				"current_version": current_version,
			}
		active_runtime.throw(message, conflict_error)

	def verify_document(self, meta: Any, doc: Any, sent_version: str, message: str) -> str:
		current_version = self.effective_version(meta, doc)
		if sent_version != current_version:
			self.raise_conflict(doc, current_version, message)
		return current_version

	def verify_row(
		self,
		doc: Any,
		existing_row: Any,
		sent_row_version: str | None,
		current_document_version: str,
		message: str,
	) -> None:
		if sent_row_version is None:
			return
		row_modified = getattr(existing_row, "modified", None)
		expected_row_version = str(doc.modified) if row_modified is None else str(row_modified)
		if sent_row_version != expected_row_version:
			conflict_version = max(current_document_version, expected_row_version)
			self.raise_conflict(doc, conflict_version, message)


class ChildTablePlanner:
	"""Separate child table submissions into explicit row additions, updates and deletions."""

	_port: ClassVar[RecordEditPort]

	def __init__(self, *, version_guard: ChildRowVersionGuard | None = None) -> None:
		self._version_guard = self._port.version_guard() if version_guard is None else version_guard

	def plan_for_create(
		self,
		meta: Any,
		table_rows: Mapping[str, Sequence[SubmittedChildRow]],
	) -> tuple[ChildTablePlan, ...]:
		plans: list[ChildTablePlan] = []
		for fieldname, submitted_rows in table_rows.items():
			table_field = meta.get_field(fieldname)
			child_doctype = getattr(table_field, "options", None) or table_field.get("options")
			additions: list[ChildRowAddition] = []
			for position, submitted_row in enumerate(submitted_rows, start=1):
				if submitted_row.row_name is not None or submitted_row.row_version is not None:
					self._port.reject()
				additions.append(
					ChildRowAddition(position=position, fields=dict(submitted_row.fields))
				)
			ordered = tuple(additions)
			plans.append(
				ChildTablePlan(
					fieldname=fieldname,
					child_doctype=str(child_doctype),
					additions=ordered,
					updates=(),
					deletions=(),
					ordered_operations=ordered,
				)
			)
		return tuple(plans)

	def _owned_rows_by_name(self, doc: Any, fieldname: str) -> dict[str, Any]:
		doc_getter = getattr(doc, "get", None)
		current_rows = list(
			(doc_getter(fieldname) if callable(doc_getter) else getattr(doc, fieldname, None)) or ()
		)
		owned: dict[str, Any] = {}
		for existing_row in current_rows:
			existing_name = getattr(existing_row, "name", None)
			if not isinstance(existing_name, str) or not existing_name:
				self._port.reject()
			row_parent = getattr(existing_row, "parent", doc.name)
			row_parenttype = getattr(existing_row, "parenttype", doc.doctype)
			row_parentfield = getattr(existing_row, "parentfield", fieldname)
			if (row_parent, row_parenttype, row_parentfield) != (doc.name, doc.doctype, fieldname):
				self._port.reject()
			owned[existing_name] = existing_row
		return owned

	def plan_for_update(
		self,
		meta: Any,
		doc: Any,
		sent_version: str,
		table_rows: Mapping[str, Sequence[SubmittedChildRow]],
		conflict_message: str,
	) -> tuple[ChildTablePlan, ...]:
		current_version = self._version_guard.verify_document(meta, doc, sent_version, conflict_message)
		plans: list[ChildTablePlan] = []
		for fieldname, submitted_rows in table_rows.items():
			table_field = meta.get_field(fieldname)
			child_doctype = getattr(table_field, "options", None) or table_field.get("options")
			owned_by_name = self._owned_rows_by_name(doc, fieldname)
			additions: list[ChildRowAddition] = []
			updates: list[ChildRowUpdate] = []
			ordered_operations: list[ChildRowAddition | ChildRowUpdate] = []
			retained_names: set[str] = set()

			for position, submitted_row in enumerate(submitted_rows, start=1):
				if submitted_row.row_name is None:
					addition = ChildRowAddition(position=position, fields=dict(submitted_row.fields))
					additions.append(addition)
					ordered_operations.append(addition)
					continue
				if submitted_row.row_name in retained_names:
					self._port.reject()
				existing_row = owned_by_name.get(submitted_row.row_name)
				if existing_row is None:
					self._port.reject()
				self._version_guard.verify_row(
					doc,
					existing_row,
					submitted_row.row_version,
					current_version,
					conflict_message,
				)
				retained_names.add(submitted_row.row_name)
				update_op = ChildRowUpdate(
					row_name=submitted_row.row_name,
					position=position,
					fields=dict(submitted_row.fields),
					target_row=existing_row,
				)
				updates.append(update_op)
				ordered_operations.append(update_op)

			deletions = tuple(
				ChildRowDeletion(row_name=existing_name, target_row=existing_row)
				for existing_name, existing_row in owned_by_name.items()
				if existing_name not in retained_names
			)
			plans.append(
				ChildTablePlan(
					fieldname=fieldname,
					child_doctype=str(child_doctype),
					additions=tuple(additions),
					updates=tuple(updates),
					deletions=deletions,
					ordered_operations=tuple(ordered_operations),
				)
			)
		return tuple(plans)


class _FallbackChildRow:
	"""Minimal child row carrier used only when a test double omits `Document.append`."""

	def __init__(
		self,
		doctype: str,
		*,
		parent: str | None,
		parenttype: str | None,
		parentfield: str,
		fields: Mapping[str, Any],
	) -> None:
		self.doctype = doctype
		self.name = None
		self.parent = parent
		self.parenttype = parenttype
		self.parentfield = parentfield
		self.idx = 0
		self.__islocal = 1
		for field_key, cell_entry in fields.items():
			setattr(self, field_key, cell_entry)

	def get(self, key: str, default=None):
		if key == "__islocal":
			return self.__islocal
		return getattr(self, key, default)

	def set(self, key: str, cell_entry: Any) -> None:
		setattr(self, key, cell_entry)


class ChildTableApplier:
	"""Apply separated child row deletions, updates and additions in sequence."""

	def __init__(self, *, length_guard: "RecordGraphemeLengthGuard | None" = None) -> None:
		self._length_guard = length_guard

	@staticmethod
	def delete_rows(current_rows: Sequence[Any], deletions: Sequence[ChildRowDeletion]) -> list[Any]:
		deleted_names = {deletion.row_name for deletion in deletions}
		return [row for row in current_rows if getattr(row, "name", None) not in deleted_names]

	def update_row(self, update_op: ChildRowUpdate) -> Any:
		target_row = update_op.target_row
		setter = getattr(target_row, "set", None)
		for field_key, cell_entry in update_op.fields.items():
			if callable(setter):
				setter(field_key, cell_entry)
			else:
				setattr(target_row, field_key, cell_entry)
		target_row.idx = update_op.position
		if self._length_guard is not None:
			self._length_guard.install(target_row)
		return target_row

	def add_row(
		self,
		doc: Any,
		fieldname: str,
		child_doctype: str,
		addition: ChildRowAddition,
	) -> Any:
		row_payload = dict(addition.fields)
		appender = getattr(doc, "append", None)
		if callable(appender):
			created_row = appender(fieldname, row_payload)
		else:
			created_row = _FallbackChildRow(
				child_doctype,
				parent=getattr(doc, "name", None),
				parenttype=getattr(doc, "doctype", None),
				parentfield=fieldname,
				fields=row_payload,
			)
		created_row.idx = addition.position
		if self._length_guard is not None:
			self._length_guard.install(created_row)
		return created_row

	@staticmethod
	def _assign_table(doc: Any, fieldname: str, ordered_rows: list[Any]) -> None:
		for position, child_row in enumerate(ordered_rows, start=1):
			child_row.idx = position
		setter = getattr(doc, "set", None)
		if callable(setter):
			setter(fieldname, ordered_rows)
		else:
			setattr(doc, fieldname, list(ordered_rows))
		doc_getter = getattr(doc, "get", None)
		stored_rows = (
			doc_getter(fieldname) if callable(doc_getter) else getattr(doc, fieldname, ordered_rows)
		)
		for position, child_row in enumerate(stored_rows or (), start=1):
			child_row.idx = position

	def apply(self, doc: Any, plans: Sequence[ChildTablePlan]) -> None:
		doc_getter = getattr(doc, "get", None)
		for plan in plans:
			current_rows = list(
				(doc_getter(plan.fieldname) if callable(doc_getter) else getattr(doc, plan.fieldname, None))
				or ()
			)
			surviving_rows = self.delete_rows(current_rows, plan.deletions)
			if plan.deletions:
				self._assign_table(doc, plan.fieldname, surviving_rows)
			ordered_rows: list[Any] = []
			for operation in plan.ordered_operations:
				if isinstance(operation, ChildRowUpdate):
					ordered_rows.append(self.update_row(operation))
				else:
					ordered_rows.append(
						self.add_row(doc, plan.fieldname, plan.child_doctype, operation)
					)
			self._assign_table(doc, plan.fieldname, ordered_rows)

