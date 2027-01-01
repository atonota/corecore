# SPDX-License-Identifier: MIT
"""Reference suggestions for Link and Dynamic Link fields and table cells."""

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import frappe
from frappe import _

from platform_core.ai import policy
from platform_core.ai.errors import CONTEXT, ToolDenied
from platform_core.ai.field_parts.access import (
	readable,
	writable,
)
from platform_core.ai.field_parts.meta import (
	get_meta,
	is_personal,
)
from platform_core.ai.field_parts.type_policy import (
	STANDARD_FIELDS,
	FieldPolicyService,
	field_policy_service,
)

if TYPE_CHECKING:
	from frappe.model.meta import Meta

REFERENCE_FIELD_TYPES = ("Link", "Dynamic Link")
REFERENCE_SCHEMA_TARGETS = frozenset({"DocType"})
DEFAULT_CANDIDATE_LIMIT = 20
MAX_REFERENCE_CONTEXT_CHARS = 280
REFERENCE_ROUTE_CONFIG_KEY = "ai_reference_suggestion_route"


@dataclass(frozen=True, slots=True)
class ReferenceCandidate:
	"""One accessible target record found on the current company site."""

	record_id: str
	label: str = ""


@dataclass(frozen=True, slots=True)
class ReferenceSuggestion:
	"""Server-validated record suggestion constrained to accessible candidates."""

	fieldname: str
	target_doctype: str
	record_id: str
	candidates: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CellAddress:
	"""One child table cell fixed by identity: table field, row `name` and child field."""

	table: str
	row: str
	field: str


@dataclass(frozen=True, slots=True)
class CellReferenceSuggestion:
	"""Server-validated record suggestion bound to one child table row by its identity."""

	table: str
	row: str
	idx: int | None
	fieldname: str
	target_doctype: str
	record_id: str
	candidates: tuple[str, ...]


def _find_row(doc, table_fieldname: str, row_name: Any):
	"""Find the current child row by its `name`. The row position is never used."""
	if not isinstance(row_name, str) or not row_name.strip():
		return None
	rows = _read_doc_attribute(doc, table_fieldname)
	if not isinstance(rows, (list, tuple)):
		return None
	return next((row for row in rows if _read_doc_attribute(row, "name") == row_name), None)


def row_position(row) -> int | None:
	position = _read_doc_attribute(row, "idx")
	return position if type(position) is int else None


def _read_doc_attribute(doc, fieldname: str) -> Any:
	getter = getattr(doc, "get", None)
	if callable(getter):
		return getter(fieldname)
	return getattr(doc, fieldname, None)


def _find_meta_field(meta, fieldname: str):
	finder = getattr(meta, "get_field", None)
	if callable(finder):
		return finder(fieldname)
	return next(
		(entry for entry in getattr(meta, "fields", ()) if getattr(entry, "fieldname", None) == fieldname),
		None,
	)


def _can_read_target_record(target_doctype: str, record_id: str) -> bool:
	flags = getattr(frappe, "flags", None)
	previous_mute = getattr(flags, "mute_messages", False) if flags is not None else False
	if flags is not None:
		flags.mute_messages = True
	try:
		session = getattr(frappe, "session", None)
		current_user = getattr(session, "user", None)
		return bool(frappe.has_permission(target_doctype, "read", doc=record_id, user=current_user))
	finally:
		if flags is not None:
			flags.mute_messages = previous_mute


class ReferenceCandidateFinder:
	"""Find accessible target records on the current site for a Link or Dynamic Link field."""

	def __init__(self, field_policies: FieldPolicyService, max_candidates: int = DEFAULT_CANDIDATE_LIMIT):
		if field_policies is None or not callable(getattr(field_policies, "allows_outbound", None)):
			raise TypeError("ReferenceCandidateFinder requires a FieldPolicyService.")
		if type(max_candidates) is not int or max_candidates < 1:
			raise ValueError("max_candidates must be a positive integer.")
		self.field_policies = field_policies
		self.max_candidates = max_candidates

	def resolve_target_doctype(
		self, doc, source_meta: "Meta", field, parenttype: str | None = None
	) -> str | None:
		fieldtype = getattr(field, "fieldtype", None)
		if fieldtype not in REFERENCE_FIELD_TYPES:
			raise ToolDenied(
				"field_not_permitted",
				_("Field {0} is not a reference field.", context=CONTEXT).format(
					getattr(field, "fieldname", "")
				),
			)
		options = getattr(field, "options", None)
		if not isinstance(options, str) or not options.strip():
			return None
		if fieldtype == "Link":
			target_doctype = options.strip()
		else:
			type_fieldname = options.strip()
			if type_fieldname not in readable(source_meta, parenttype):
				return None
			raw_target = _read_doc_attribute(doc, type_fieldname)
			if not isinstance(raw_target, str) or not raw_target.strip():
				return None
			target_doctype = raw_target.strip()
		if target_doctype in policy.READ_BLOCKED or target_doctype in REFERENCE_SCHEMA_TARGETS:
			return None
		return target_doctype

	def find(
		self, doc, source_meta: "Meta", field, parenttype: str | None = None
	) -> tuple[str | None, tuple[ReferenceCandidate, ...]]:
		target_doctype = self.resolve_target_doctype(doc, source_meta, field, parenttype)
		if not target_doctype:
			return None, ()
		try:
			target_meta = get_meta(target_doctype)
		except ToolDenied:
			return None, ()
		if getattr(target_meta, "istable", False) or not frappe.has_permission(target_doctype, "read"):
			return target_doctype, ()
		if getattr(target_meta, "issingle", False):
			if _can_read_target_record(target_doctype, target_doctype):
				return target_doctype, (ReferenceCandidate(target_doctype),)
			return target_doctype, ()

		title_fieldname = getattr(target_meta, "title_field", None)
		include_title = False
		if isinstance(title_fieldname, str) and title_fieldname and title_fieldname != "name":
			title_field = _find_meta_field(target_meta, title_fieldname)
			if (
				title_field is not None
				and title_fieldname in readable(target_meta)
				and not policy.is_secret_field(title_field)
				and not is_personal(title_field)
				and self.field_policies.allows_outbound(target_doctype, title_field)
			):
				include_title = True
		wanted_fields = ["name", title_fieldname] if include_title else ["name"]
		rows = frappe.get_list(
			target_doctype,
			fields=wanted_fields,
			order_by="modified desc, name asc",
			limit_page_length=self.max_candidates,
		)
		candidates: list[ReferenceCandidate] = []
		seen_ids: set[str] = set()
		for row in (rows or ())[: self.max_candidates]:
			record_id = row.get("name") if isinstance(row, dict) else getattr(row, "name", None)
			if not isinstance(record_id, str) or not record_id.strip() or record_id in seen_ids:
				continue
			if not _can_read_target_record(target_doctype, record_id):
				continue
			seen_ids.add(record_id)
			label = ""
			if include_title:
				raw_label = (
					row.get(title_fieldname)
					if isinstance(row, dict)
					else getattr(row, title_fieldname, None)
				)
				if isinstance(raw_label, str) and raw_label.strip():
					label = raw_label.strip()[:MAX_REFERENCE_CONTEXT_CHARS]
			candidates.append(ReferenceCandidate(record_id=record_id, label=label))
		return target_doctype, tuple(candidates)


class ReferenceSelector:
	"""Interface for choosing one record identifier from server-approved candidates."""

	def select(
		self,
		*,
		doctype: str,
		fieldname: str,
		target_doctype: str,
		candidates: tuple[ReferenceCandidate, ...],
		context: dict[str, Any],
	) -> str | None:
		raise NotImplementedError


class GatewayReferenceSelector(ReferenceSelector):
	"""Ask the tenant model gateway to pick one record from the allowed candidate set."""

	def __init__(self, route: str, complete_fn=None):
		if not isinstance(route, str) or not route.strip():
			raise ValueError("GatewayReferenceSelector requires a non-empty route.")
		if complete_fn is not None and not callable(complete_fn):
			raise TypeError("GatewayReferenceSelector complete_fn must be callable.")
		self.route = route.strip()
		self._complete_fn = complete_fn

	def select(
		self,
		*,
		doctype: str,
		fieldname: str,
		target_doctype: str,
		candidates: tuple[ReferenceCandidate, ...],
		context: dict[str, Any],
	) -> str | None:
		if not candidates:
			return None
		complete_fn = self._complete_fn
		if complete_fn is None:
			from platform_core.model_gateway import api as gateway_api

			complete_fn = gateway_api.complete
		allowed_ids = [candidate.record_id for candidate in candidates]
		selection_schema = {
			"type": "object",
			"additionalProperties": False,
			"required": ["record"],
			"properties": {
				"record": {
					"type": "string",
					"enum": allowed_ids,
				}
			},
		}
		candidate_entries = [
			{"record": candidate.record_id, "label": candidate.label}
			if candidate.label
			else {"record": candidate.record_id}
			for candidate in candidates
		]
		prompt_payload = json.dumps(
			{
				"doctype": doctype,
				"field": fieldname,
				"target_doctype": target_doctype,
				"context": context,
				"candidates": candidate_entries,
			},
			ensure_ascii=False,
		)
		messages = [
			{
				"role": "system",
				"content": (
					"Select the most suitable target record for the field strictly from the "
					"provided candidates list. Reply with JSON matching the schema."
				),
			},
			{"role": "user", "content": prompt_payload},
		]
		response = complete_fn(self.route, messages, schema=selection_schema, limit=128)
		if not isinstance(response, dict):
			return None
		raw_text = response.get("text")
		if not isinstance(raw_text, str) or not raw_text.strip():
			return None
		cleaned = raw_text.strip()
		try:
			parsed = json.loads(cleaned)
		except ValueError:
			return cleaned
		if isinstance(parsed, dict):
			chosen = parsed.get("record")
			return chosen.strip() if isinstance(chosen, str) and chosen.strip() else None
		if isinstance(parsed, str) and parsed.strip():
			return parsed.strip()
		return None


class ReferenceSuggestionService:
	"""Find accessible candidates on the server and constrain AI selection to those candidates."""

	def __init__(
		self,
		field_policies: FieldPolicyService,
		candidate_finder: ReferenceCandidateFinder,
		selector: ReferenceSelector | None,
	):
		if field_policies is None or not callable(getattr(field_policies, "assign", None)):
			raise TypeError("ReferenceSuggestionService requires a FieldPolicyService.")
		if candidate_finder is None or not callable(getattr(candidate_finder, "find", None)):
			raise TypeError("ReferenceSuggestionService requires a ReferenceCandidateFinder.")
		if selector is not None and not callable(getattr(selector, "select", None)):
			raise TypeError("ReferenceSuggestionService selector must define select(...).")
		self.field_policies = field_policies
		self.candidate_finder = candidate_finder
		self.selector = selector

	def _authorize_parent(self, doc) -> tuple[str, "Meta"]:
		session_user = getattr(getattr(frappe, "session", None), "user", None)
		if not session_user or session_user == "Guest":
			raise ToolDenied("permission", _("Authentication required", context=CONTEXT))
		doctype = getattr(doc, "doctype", None)
		if not isinstance(doctype, str) or not doctype:
			raise ToolDenied("invalid_arguments", _("Invalid document.", context=CONTEXT))
		if doctype in policy.READ_BLOCKED | policy.WRITE_BLOCKED | policy.ADMIN_DOCTYPES:
			raise ToolDenied(
				"blocked_doctype",
				_("DocType {0} is closed to AI write tools.", context=CONTEXT).format(doctype),
			)
		if not frappe.has_permission(doctype, ptype="read", doc=doc) or not frappe.has_permission(
			doctype, ptype="write", doc=doc
		):
			raise ToolDenied(
				"permission", _("You do not have permission for this action.", context=CONTEXT)
			)
		source_meta = get_meta(doctype)
		if (
			policy.is_closed_by_app(doctype)
			or policy.is_framework_doctype(source_meta)
			or getattr(source_meta, "istable", False)
		):
			raise ToolDenied(
				"blocked_doctype",
				_("DocType {0} is closed to AI write tools.", context=CONTEXT).format(doctype),
			)
		return doctype, source_meta

	def _authorize_reference_field(
		self, source_meta: "Meta", fieldname: str, parenttype: str | None = None
	) -> Any:
		if not isinstance(fieldname, str) or not fieldname.isidentifier():
			raise ToolDenied("invalid_arguments", _("Unknown field: {0}", context=CONTEXT).format(fieldname))
		source_field = _find_meta_field(source_meta, fieldname)
		if source_field is None:
			raise ToolDenied("invalid_arguments", _("Unknown field: {0}", context=CONTEXT).format(fieldname))
		if policy.is_secret_field(source_field):
			raise ToolDenied("secret_field", _("Field {0} is secret.", context=CONTEXT).format(fieldname))
		if getattr(source_field, "fieldtype", None) not in REFERENCE_FIELD_TYPES:
			raise ToolDenied(
				"field_not_permitted",
				_("Field {0} is not a reference field.", context=CONTEXT).format(fieldname),
			)
		if (
			bool(getattr(source_field, "hidden", False))
			or bool(getattr(source_field, "read_only", False))
			or is_personal(source_field)
		):
			raise ToolDenied(
				"field_not_permitted", _("You may not write field {0}.", context=CONTEXT).format(fieldname)
			)
		assigned = self.field_policies.assign(
			getattr(source_meta, "name", "") or "",
			source_field,
			can_read_field=fieldname in readable(source_meta, parenttype),
			can_write_field=fieldname in writable(source_meta, parenttype),
			write_open=True,
		)
		if not assigned.outbound_allowed or "propose" not in assigned.capabilities:
			raise ToolDenied(
				"field_not_permitted", _("You may not write field {0}.", context=CONTEXT).format(fieldname)
			)
		return source_field

	def _authorize_field(self, doc, fieldname: str) -> tuple[str, "Meta", Any]:
		doctype, source_meta = self._authorize_parent(doc)
		return doctype, source_meta, self._authorize_reference_field(source_meta, fieldname)

	def _authorize_cell(self, doc, cell: "CellAddress") -> tuple[str, "Meta", Any, Any]:
		"""Authorize one child table cell and find its row by the row identity, never by position."""
		if not isinstance(cell, CellAddress):
			raise ToolDenied("invalid_arguments", _("Invalid table cell.", context=CONTEXT))
		doctype, parent_meta = self._authorize_parent(doc)
		table_fieldname = cell.table
		if not isinstance(table_fieldname, str) or not table_fieldname.isidentifier():
			raise ToolDenied(
				"invalid_arguments", _("Unknown field: {0}", context=CONTEXT).format(table_fieldname)
			)
		table_field = _find_meta_field(parent_meta, table_fieldname)
		if table_field is None or getattr(table_field, "fieldtype", None) != "Table":
			raise ToolDenied(
				"invalid_arguments", _("Unknown field: {0}", context=CONTEXT).format(table_fieldname)
			)
		child_doctype = getattr(table_field, "options", None)
		if (
			not isinstance(child_doctype, str)
			or not child_doctype.strip()
			or child_doctype in policy.READ_BLOCKED | policy.WRITE_BLOCKED | policy.ADMIN_DOCTYPES
			or bool(getattr(table_field, "hidden", False))
			or bool(getattr(table_field, "read_only", False))
			or table_fieldname not in readable(parent_meta)
			or table_fieldname not in writable(parent_meta)
		):
			raise ToolDenied(
				"field_not_permitted",
				_("You may not write field {0}.", context=CONTEXT).format(table_fieldname),
			)
		child_meta = get_meta(child_doctype.strip())
		if not getattr(child_meta, "istable", False):
			raise ToolDenied(
				"field_not_permitted",
				_("You may not write field {0}.", context=CONTEXT).format(table_fieldname),
			)
		child_field = self._authorize_reference_field(child_meta, cell.field, doctype)
		row = _find_row(doc, table_fieldname, cell.row)
		if row is None:
			raise ToolDenied("not_found", _("The table row no longer exists.", context=CONTEXT))
		return doctype, child_meta, child_field, row

	def _outbound_context(
		self, doc, source_meta: "Meta", excluded_fieldname: str, parenttype: str | None = None
	) -> dict[str, Any]:
		allowed_fields = readable(source_meta, parenttype) - set(STANDARD_FIELDS) - {excluded_fieldname}
		context_fields: dict[str, Any] = {}
		for entry in getattr(source_meta, "fields", ()):
			entry_name = getattr(entry, "fieldname", None)
			if (
				not entry_name
				or entry_name not in allowed_fields
				or bool(getattr(entry, "hidden", False))
				or policy.is_secret_field(entry)
				or is_personal(entry)
				or getattr(entry, "fieldtype", None)
				in ("Table", "Table MultiSelect", "Attach", "Attach Image")
			):
				continue
			raw_entry = _read_doc_attribute(doc, entry_name)
			if raw_entry is None or raw_entry == "":
				continue
			if isinstance(raw_entry, str):
				context_fields[entry_name] = raw_entry[:MAX_REFERENCE_CONTEXT_CHARS]
			elif isinstance(raw_entry, (int, float, bool)):
				context_fields[entry_name] = raw_entry
		return context_fields

	def accessible_candidates(
		self, doc, fieldname: str
	) -> tuple[str | None, tuple[ReferenceCandidate, ...]]:
		_doctype, source_meta, source_field = self._authorize_field(doc, fieldname)
		return self.candidate_finder.find(doc, source_meta, source_field)

	def suggest(self, doc, fieldname: str) -> ReferenceSuggestion | None:
		doctype, source_meta, source_field = self._authorize_field(doc, fieldname)
		target_doctype, candidates = self.candidate_finder.find(doc, source_meta, source_field)
		if not target_doctype or not candidates or self.selector is None:
			return None
		context_fields = self._outbound_context(doc, source_meta, fieldname)
		try:
			chosen = self.selector.select(
				doctype=doctype,
				fieldname=fieldname,
				target_doctype=target_doctype,
				candidates=candidates,
				context=context_fields,
			)
		except TimeoutError:
			return None
		allowed_ids = tuple(candidate.record_id for candidate in candidates)
		if not isinstance(chosen, str) or chosen not in allowed_ids:
			return None
		# Re-check permissions on both source field and target record after the model call.
		self._authorize_field(doc, fieldname)
		if not frappe.has_permission(target_doctype, "read") or not _can_read_target_record(
			target_doctype, chosen
		):
			return None
		return ReferenceSuggestion(
			fieldname=fieldname,
			target_doctype=target_doctype,
			record_id=chosen,
			candidates=allowed_ids,
		)

	def accessible_cell_candidates(
		self, doc, cell: "CellAddress"
	) -> tuple[str | None, tuple[ReferenceCandidate, ...], Any]:
		"""Return the target DocType, the allowed candidates and the current row of one cell."""
		doctype, child_meta, child_field, row = self._authorize_cell(doc, cell)
		target_doctype, candidates = self.candidate_finder.find(row, child_meta, child_field, doctype)
		return target_doctype, candidates, row

	def suggest_cell(self, doc, cell: "CellAddress") -> CellReferenceSuggestion | None:
		"""Suggest a record for one child table cell and bind the answer to the same row identity."""
		doctype, child_meta, child_field, row = self._authorize_cell(doc, cell)
		target_doctype, candidates = self.candidate_finder.find(row, child_meta, child_field, doctype)
		if not target_doctype or not candidates or self.selector is None:
			return None
		context_fields = self._outbound_context(row, child_meta, cell.field, doctype)
		try:
			chosen = self.selector.select(
				doctype=doctype,
				fieldname=f"{cell.table}.{cell.field}",
				target_doctype=target_doctype,
				candidates=candidates,
				context=context_fields,
			)
		except TimeoutError:
			return None
		allowed_ids = tuple(candidate.record_id for candidate in candidates)
		if not isinstance(chosen, str) or chosen not in allowed_ids:
			return None
		# The rows may have moved or gone during the model call. Find the row again by its identity.
		# The caller must pass the server copy of the parent; `preview` then rejects a changed version.
		_doctype, child_meta, child_field, current_row = self._authorize_cell(doc, cell)
		if (
			self.candidate_finder.resolve_target_doctype(current_row, child_meta, child_field, doctype)
			!= target_doctype
		):
			return None
		if not frappe.has_permission(target_doctype, "read") or not _can_read_target_record(
			target_doctype, chosen
		):
			return None
		return CellReferenceSuggestion(
			table=cell.table,
			row=cell.row,
			idx=row_position(current_row),
			fieldname=cell.field,
			target_doctype=target_doctype,
			record_id=chosen,
			candidates=allowed_ids,
		)


def site_reference_selector() -> GatewayReferenceSelector | None:
	"""Return the site's configured gateway selector, or None when no route is set."""
	site_conf = getattr(frappe, "conf", None)
	route = site_conf.get(REFERENCE_ROUTE_CONFIG_KEY) if hasattr(site_conf, "get") else None
	if isinstance(route, str) and route.strip():
		return GatewayReferenceSelector(route)
	return None


def reference_suggestion_service(
	selector: ReferenceSelector | None = None,
) -> ReferenceSuggestionService:
	"""Build the production reference suggestion service with its injected collaborators."""
	policies = field_policy_service()
	finder = ReferenceCandidateFinder(policies)
	active_selector = site_reference_selector() if selector is None else selector
	return ReferenceSuggestionService(policies, finder, active_selector)
