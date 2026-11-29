"""AJA-197: close generic financial writes without intercepting Press's internal billing."""

import json

import frappe
from frappe import _

from press_tr.press_identity import operators

FINANCIAL_DOCTYPES = frozenset({"Invoice", "Balance Transaction"})
READ_METHODS = frozenset(
	{
		"get",
		"get_doc",
		"get_list",
		"get_count",
		"get_value",
		"get_single_value",
		"get_meta",
		"get_doc_permissions",
		"has_permission",
		"get_permission",
		"document_list",
		"count",
		"copy_doc",
		"get_import_status",
		"get_import_log_count",
		"get_import_logs",
		"get_import_fields",
		"download_template",
		"get_users",
		"get_shared",
	}
)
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


def deny() -> None:
	frappe.throw(
		_("Financial changes require a billing operator.", context="press_tr"), frappe.PermissionError
	)


def is_file_target(payload: dict) -> bool:
	return "File" in (payload.get("doctype"), payload.get("dt"))


def file_names(payload: dict) -> list[str]:
	names = []
	for key in FILE_NAME_KEYS:
		if key in payload:
			if not isinstance(payload[key], str):
				deny()
			names.append(payload[key])
	for key in FILE_BATCH_KEYS:
		batch = payload.get(key, [])
		if isinstance(batch, str):
			try:
				batch = json.loads(batch)
			except ValueError, RecursionError:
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


def document_types(payload, depth: int = 0) -> set[str]:
	if depth > MAX_DOCUMENT_DEPTH:
		deny()
	if isinstance(payload, str):
		if not payload.lstrip().startswith(("{", "[")):
			return set()
		try:
			payload = json.loads(payload)
		except ValueError, RecursionError:
			deny()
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


def parent_fields(payload, depth: int = 0) -> bool:
	if depth > MAX_DOCUMENT_DEPTH:
		deny()
	if isinstance(payload, str):
		if not payload.lstrip().startswith(("{", "[")):
			return payload.startswith("parent")
		try:
			payload = json.loads(payload)
		except ValueError, RecursionError:
			deny()
	if isinstance(payload, list):
		return any(parent_fields(row, depth + 1) for row in payload)
	if not isinstance(payload, dict):
		return False
	if any(isinstance(key, str) and key.startswith("parent") for key in payload):
		return True
	nested = [payload[key] for key in (*PAYLOAD_KEYS, "fieldname") if payload.get(key) is not None]
	return any(parent_fields(entry, depth + 1) for entry in nested)


def moves_parent(sources: list[dict]) -> bool:
	# AJA-3485: an update can rewrite the parent link and move an existing row under a financial
	# record. The link can come through set_value's fieldname or directly in the document body.
	return any(parent_fields(source) for source in sources)


def child_rows_are_financial(children: list[str], sources: list[dict]) -> bool:
	# AJA-3485: a child table can be shared by several parents. An existing row is judged by the
	# parent stored on it. Otherwise the request falls back to the financial table definitions.
	nested = set()
	for source in sources:
		for key in PAYLOAD_KEYS:
			if source.get(key) is not None:
				nested.update(document_types(source[key], 1))
	names = sorted({name for source in sources for name in file_names(source)})
	direct = names and not moves_parent(sources)
	tables = None
	for doctype in sorted(children):
		if direct and doctype not in nested:
			rows = frappe.db.get_all(doctype, filters={"name": ["in", names]}, fields=["name", "parenttype"])
			if {row["name"] for row in rows} >= set(names):
				if any(row["parenttype"] in FINANCIAL_DOCTYPES for row in rows):
					return True
				continue
		if tables is None:
			tables = financial_tables()
		if doctype in tables:
			return True
	return False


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
	if name in READ_METHODS or (module, name) in DESK_READS:
		return
	if name == "read_doc" and not payload.get("run_method"):
		return
	# Press checks invoice ownership; this exception covers no other method or document.
	if module == "press.api.client" and name == "run_doc_method" and is_payment_link(arguments, payload):
		return
	# Other handler entry points are unrelated to arbitrary document writes.
	if module == "frappe.handler" and name not in {"run_doc_method", "upload_file"}:
		return
	doctypes = document_types(arguments or {}) | document_types(payload)
	# AJA-3446: the route and the body are one request. The File type can come from one source and
	# its name from the other, so the attachment parent is resolved from both together.
	sources = [source for source in (arguments, payload) if isinstance(source, dict)]
	if any(is_file_target(source) for source in sources):
		doctypes.update(file_parents([name for source in sources for name in file_names(source)]))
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
