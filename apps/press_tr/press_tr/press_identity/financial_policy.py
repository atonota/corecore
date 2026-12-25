# SPDX-License-Identifier: AGPL-3.0
"""AJA-197: close generic financial writes without intercepting Press's internal billing."""

import json

import frappe
from frappe import _

from press_tr.press_identity import operators

FINANCIAL_DOCTYPES = frozenset({"Invoice", "Balance Transaction"})
# AJA-3485: each generic read is bound to the Frappe 16 or Press module that defines it, so a write
# function in another module cannot borrow a read name.
READ_METHODS = frozenset(
	{
		("frappe.client", "get"),
		("frappe.client", "get_list"),
		("frappe.client", "get_count"),
		("frappe.client", "get_value"),
		("frappe.client", "get_single_value"),
		("frappe.client", "has_permission"),
		("frappe.client", "get_doc_permissions"),
		("frappe.desk.reportview", "get"),
		("frappe.desk.reportview", "get_list"),
		("frappe.desk.reportview", "get_count"),
		("frappe.api.v1", "document_list"),
		("frappe.api.v2", "document_list"),
		("frappe.api.v2", "get_meta"),
		("frappe.api.v2", "count"),
		("frappe.api.v2", "copy_doc"),
		("frappe.core.doctype.data_import.data_import", "get_import_status"),
		("frappe.core.doctype.data_import.data_import", "get_import_log_count"),
		("frappe.core.doctype.data_import.data_import", "get_import_logs"),
		("frappe.core.doctype.data_import.data_import", "get_import_fields"),
		("frappe.core.doctype.data_import.data_import", "download_template"),
		("frappe.share", "get_users"),
		("frappe.share", "get_shared"),
		("press.api.client", "get"),
		("press.api.client", "get_list"),
	}
)
# A REST read runs a document method when run_method is sent, so it is open only without it.
REST_READS = frozenset({("frappe.api.v1", "read_doc"), ("frappe.api.v2", "read_doc")})
# Desk form, list and print views read through these endpoints. Each entry is bound to its module,
# so a write module cannot borrow a read name. Frappe's own read permission still applies.
DESK_READS = frozenset(
	{
		("frappe.desk.form.load", "getdoc"),
		("frappe.desk.form.load", "getdoctype"),
		("frappe.desk.form.load", "get_docinfo"),
		("frappe.desk.search", "search_link"),
		("frappe.desk.search", "search_widget"),
		("frappe.desk.search", "get_link_title"),
		("frappe.client", "validate_link"),
		("frappe.client", "validate_link_and_fetch"),
		("frappe.desk.reportview", "get_sidebar_stats"),
		("frappe.desk.reportview", "get_stats"),
		("frappe.desk.listview", "get_list_settings"),
		("frappe.desk.listview", "get_group_by_count"),
		("frappe.desk.notifications", "get_open_count"),
		("frappe.desk.form.linked_with", "get_linked_docs"),
		("frappe.desk.form.linked_with", "get_linked_doctypes"),
		("frappe.desk.form.linked_with", "get_submitted_linked_docs"),
		("frappe.desk.form.utils", "get_next"),
		("frappe.model.workflow", "get_transitions"),
		("frappe.utils.print_format", "download_pdf"),
		("frappe.www.printview", "get_html_and_style"),
	}
)
DOCUMENT_KEYS = frozenset({"doctype", "dt", "parenttype", "reference_doctype", "attached_to_doctype"})
PAYLOAD_KEYS = frozenset({"doc", "docs", "document", "data", "args"})
MAX_DOCUMENT_DEPTH = 16
FILE_NAME_KEYS = ("name", "docname", "dn", "old_name")
FILE_BATCH_KEYS = ("names", "docnames", "items")
# AJA-201: the dashboard opens an invoice's payment link through this read-only method.
PAYMENT_LINK = {"dt": "Invoice", "method": "stripe_payment_url"}


class DocumentFields(dict):
	"""The fields of one document. Keys such as data or doc are field values, not parameters."""


def deny() -> None:
	frappe.throw(
		_("Financial changes require a billing operator.", context="press_tr"), frappe.PermissionError
	)


def is_file_target(payload: dict) -> bool:
	return "File" in (payload.get("doctype"), payload.get("dt"))


def single_names(payload: dict) -> list[str]:
	if isinstance(payload, DocumentFields):
		# AJA-3485: a REST body holds fields of the route's record. The route carries its name.
		return []
	names = []
	for key in FILE_NAME_KEYS:
		if key in payload:
			if not isinstance(payload[key], str):
				deny()
			names.append(payload[key])
	return names


def file_names(payload: dict) -> list[str]:
	names = single_names(payload)
	if isinstance(payload, DocumentFields):
		return names
	for key in FILE_BATCH_KEYS:
		batch = payload.get(key, [])
		if isinstance(batch, str):
			try:
				batch = json.loads(batch)
			except (ValueError, RecursionError):
				deny()
		if not isinstance(batch, list) or any(not isinstance(name, str) for name in batch):
			deny()
		names.extend(batch)
	return names


def file_parents(names: list[str]) -> set[str]:
	if not names:
		return set()
	# File privacy/URL changes can write the attached field through db.set_value.
	# Resolve the old server-side attachment even if the request claims another parent.
	parent = frappe.db.get_value(
		"File",
		{"name": ["in", names], "attached_to_doctype": ["in", sorted(FINANCIAL_DOCTYPES)]},
		"attached_to_doctype",
	)
	return {parent} if isinstance(parent, str) else set()


def parsed(payload, depth: int):
	"""Decodes a JSON document parameter. Text that is not JSON stays text."""
	if depth > MAX_DOCUMENT_DEPTH:
		deny()
	if isinstance(payload, str) and payload.lstrip().startswith(("{", "[")):
		try:
			return json.loads(payload)
		except RecursionError:
			deny()
		except ValueError:
			# AJA-3485: a free text field can hold "[draft]". Frappe decodes with the same json.loads,
			# so text that fails here never reaches a handler as a document.
			return payload
	return payload


# AJA-3485: Frappe 16 frappe/api/v1.py and v2.py build the route's document from the body.
REST_DOCUMENT_METHODS = frozenset(
	{
		("frappe.api.v1", "create_doc"),
		("frappe.api.v1", "update_doc"),
		("frappe.api.v2", "create_doc"),
		("frappe.api.v2", "update_doc"),
	}
)


def rest_body(module: str, name: str, arguments, payload):
	"""Returns the body as document fields when a REST call writes the route's document."""
	if (module, name) not in REST_DOCUMENT_METHODS or not isinstance(payload, dict):
		return payload
	if not isinstance(arguments, dict) or not isinstance(arguments.get("doctype"), str):
		return payload
	body = dict(payload)
	if module == "frappe.api.v1" and body.get("data") is not None:
		# v1 get_request_form_data reads the data parameter as the document. If it is not JSON,
		# v1 falls back to the whole form, which the other keys already describe.
		decoded = parsed(body["data"], 1)
		if isinstance(decoded, dict):
			body.pop("data")
			body.update(decoded)
	return DocumentFields(body)


def is_document(payload) -> bool:
	return isinstance(payload, dict) and any(isinstance(payload.get(key), str) for key in ("doctype", "dt"))


def is_parameters(payload: dict, depth: int) -> bool:
	"""True when doc, data or args in this dict are request parameters, not document fields."""
	# AJA-3485: the request and its wrappers carry documents in these keys. A nested document can
	# have its own field named data or args. That value is a field value, not another document.
	if isinstance(payload, DocumentFields):
		return False
	return depth == 0 or not is_document(payload)


def document_types(payload, depth: int = 0) -> set[str]:
	payload = parsed(payload, depth)
	if isinstance(payload, list):
		found = set()
		for row in payload:
			found.update(document_types(row, depth + 1))
		return found
	if not isinstance(payload, dict):
		return set()
	found = {payload[key] for key in DOCUMENT_KEYS if isinstance(payload.get(key), str)}
	if is_file_target(payload):
		found.update(file_parents(file_names(payload)))
	if not is_parameters(payload, depth):
		return found
	for key in PAYLOAD_KEYS:
		if payload.get(key) is not None:
			found.update(document_types(payload[key], depth + 1))
	return found


def is_payment_link(arguments, payload) -> bool:
	sources = [source for source in (arguments, payload) if isinstance(source, dict)]
	for key, expected in PAYMENT_LINK.items():
		sent = [source[key] for source in sources if key in source]
		if not sent or any(entry != expected for entry in sent):
			return False
	if any(source.get("args") for source in sources):
		return False
	return document_types(arguments or {}) | document_types(payload) == {"Invoice"}


def financial_tables() -> set[str]:
	# The meta includes Custom Field tables, which a DocField query does not list.
	return {
		field.options
		for doctype in sorted(FINANCIAL_DOCTYPES)
		for field in frappe.get_meta(doctype).get_table_fields()
	}


def written_fields(payload: dict, depth: int = 0) -> dict:
	"""Fields the request writes on this document: its own keys, set_value targets and plain bodies."""
	fields = dict(payload)
	if isinstance(payload, DocumentFields):
		return fields
	target = parsed(payload.get("fieldname"), depth + 1)
	if isinstance(target, dict):
		fields.update(target)
	elif isinstance(target, str):
		fields[target] = payload.get("value")
	for key in PAYLOAD_KEYS:
		body = parsed(payload.get(key), depth + 1)
		# A nested document is judged on its own. A plain body such as v1 data updates this document.
		if isinstance(body, dict) and not is_document(body):
			fields.update(written_fields(body, depth + 1))
	return fields


def nested_documents(payload, depth: int = 0) -> list[dict]:
	payload = parsed(payload, depth)
	if isinstance(payload, list):
		return [document for row in payload for document in nested_documents(row, depth + 1)]
	if not isinstance(payload, dict):
		return []
	found = [payload] if is_document(payload) else []
	if not is_parameters(payload, depth):
		return found
	for key in PAYLOAD_KEYS:
		if payload.get(key) is not None:
			found.extend(nested_documents(payload[key], depth + 1))
	return found


def parameter_sources(sources: list[dict]) -> list[dict]:
	return [source for source in sources if not isinstance(source, DocumentFields)]


def written_types(sources: list[dict]) -> set[str]:
	"""Document types that the request writes into link fields, such as attached_to_doctype."""
	# AJA-3485: set_value sends the target through fieldname and value. They can come from the
	# route or the body, so both sources are read as one request.
	merged = DocumentFields() if any(isinstance(source, DocumentFields) for source in sources) else {}
	for source in sources:
		merged.update(source)
	documents = [merged] + [
		document
		for source in parameter_sources(sources)
		for key in PAYLOAD_KEYS
		for document in nested_documents(source.get(key), 1)
	]
	found = set()
	for position, document in enumerate(documents):
		# The first entry is the request itself. A nested document writes only its own fields.
		fields = written_fields(document) if position == 0 else document
		for key, entry in fields.items():
			if key in DOCUMENT_KEYS and entry is not None:
				if not isinstance(entry, str):
					deny()
				found.add(entry)
	return found


def stored_parents(doctype: str, names: list[str]) -> tuple[set[str], bool]:
	"""Parent types stored on the named rows, and whether every name was found."""
	# list-limit: at most one row for each name the caller passed in.
	rows = frappe.db.get_all(doctype, filters={"name": ["in", names]}, fields=["name", "parenttype"])
	return {row["parenttype"] for row in rows}, {row["name"] for row in rows} >= set(names)


def row_is_financial(doctype: str, fields: dict, names: list[str], tables) -> bool:
	# AJA-3485: a child table can be shared by several parents. The row's own parent decides.
	parent_type = fields.get("parenttype")
	if parent_type is not None and not isinstance(parent_type, str):
		deny()
	stored, complete = stored_parents(doctype, names) if names else (set(), False)
	# A stored financial parent always counts, even when another name in the batch is unknown.
	if parent_type in FINANCIAL_DOCTYPES or stored & FINANCIAL_DOCTYPES:
		return True
	if parent_type is not None:
		# The declared parent type governs where the row is written.
		return False
	if "parent" in fields or "parentfield" in fields or not complete:
		# A changed parent link or an unknown row falls back to the financial table definitions.
		return doctype in tables()
	return False


def child_rows_are_financial(children: list[str], sources: list[dict]) -> bool:
	known = {}

	def tables() -> set[str]:
		if "tables" not in known:
			known["tables"] = financial_tables()
		return known["tables"]

	# The route and the body describe one document. Its type and name can come from either source.
	request_types = {
		source[field]
		for source in sources
		for field in ("doctype", "dt")
		if isinstance(source.get(field), str)
	}

	def request_document() -> tuple[dict, list[str]]:
		fields = {}
		for source in sources:
			fields.update(written_fields(source))
		return fields, sorted({name for source in sources for name in file_names(source)})

	def nested_document(document: dict):
		# AJA-3485: a nested document holds its own rows in fields such as items. Only its own
		# name keys name a stored row.
		return lambda: (dict(document), sorted(set(single_names(document))))

	documents = [(request_types, request_document)]
	for source in parameter_sources(sources):
		for key in PAYLOAD_KEYS:
			for document in nested_documents(source.get(key), 1):
				types = {
					document[field] for field in ("doctype", "dt") if isinstance(document.get(field), str)
				}
				documents.append((types, nested_document(document)))
	judged = set()
	for types, describe in documents:
		# Fields and names are read only from a document whose type is a child table.
		targets = sorted(types & set(children))
		if not targets:
			continue
		fields, names = describe()
		for doctype in targets:
			judged.add(doctype)
			if row_is_financial(doctype, fields, names, tables):
				return True
	# A child type that came from another key, such as attached_to_doctype, has no row to judge.
	return any(doctype in tables() for doctype in set(children) - judged)


def guard_request() -> None:
	# request_policy resolves the actual callable, including overrides and v1/v2 route aliases.
	resolved = getattr(frappe.local, "press_request_target", None)
	if resolved is None:
		return
	target, arguments = resolved
	module = getattr(target, "__module__", "")
	name = getattr(target, "__name__", "")
	if not module.startswith("frappe.") and module != "press.api.client":
		return
	payload = frappe.form_dict
	if (module, name) in READ_METHODS or (module, name) in DESK_READS:
		return
	if (module, name) in REST_READS and not payload.get("run_method"):
		return
	# Press checks invoice ownership; this exception covers no other method or document.
	if module == "press.api.client" and name == "run_doc_method" and is_payment_link(arguments, payload):
		return
	# Other handler entry points are unrelated to arbitrary document writes.
	if module == "frappe.handler" and name not in {"run_doc_method", "upload_file"}:
		return
	payload = rest_body(module, name, arguments, payload)
	doctypes = document_types(arguments or {}) | document_types(payload)
	# AJA-3446: the route and the body are one request. The File type can come from one source and
	# its name from the other, so the attachment parent is resolved from both together.
	sources = [source for source in (arguments, payload) if isinstance(source, dict)]
	if any(is_file_target(source) for source in sources):
		doctypes.update(file_parents([name for source in sources for name in file_names(source)]))
	doctypes.update(written_types(sources))
	# AJA-3485: an empty link value clears the link. The stored link above is still checked.
	doctypes.discard("")
	if module == "frappe.core.doctype.data_import.data_import":
		import_name = payload.get("data_import") or payload.get("data_import_name") or payload.get("doc_name")
		if isinstance(import_name, str):
			reference = frappe.db.get_value("Data Import", import_name, "reference_doctype")
			if isinstance(reference, str):
				doctypes.add(reference)
	protected = bool(doctypes & FINANCIAL_DOCTYPES)
	children = [doctype for doctype in doctypes - FINANCIAL_DOCTYPES if frappe.get_meta(doctype).istable]
	if children and not protected:
		protected = child_rows_are_financial(children, sources)
	if not protected:
		return
	user = frappe.session.user
	if user in operators.service_users() or user not in operators.accounts():
		deny()
	roles = frappe.get_roles(user)
	if "Press Ops Billing" not in roles:
		deny()
	# operators.guard_request is the previous auth hook; it has checked and recorded this request.
	# AJA-3485: this record must agree with operator_request on the support role.
	operators.audit("financial_request", privileged_support="Press Support Agent" in roles)
