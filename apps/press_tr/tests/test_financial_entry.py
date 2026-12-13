# SPDX-License-Identifier: AGPL-3.0
"""AJA-197: generic financial writes close without breaking internal Press billing."""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch


def refuse(message, exception=PermissionError):
	raise exception(message)


class FinancialEntryTest(TestCase):
	def setUp(self):
		self.framework = Mock()
		self.framework._ = lambda text, **kwargs: text
		self.framework.PermissionError = PermissionError
		self.framework.throw.side_effect = refuse
		self.framework.session.user = "customer@example.test"
		self.framework.form_dict = {}
		self.framework.request.method = "POST"
		self.framework.get_meta.return_value = SimpleNamespace(istable=False)
		self.framework.db.exists.return_value = False
		self.framework.local = SimpleNamespace()
		self.operators = Mock()
		self.operators.accounts.return_value = {}
		self.operators.service_users.return_value = set()
		source = Path(__file__).parents[1] / "press_tr/press_identity/financial_policy.py"
		spec = importlib.util.spec_from_file_location("financial_policy_under_test", source)
		self.policy = importlib.util.module_from_spec(spec)
		with patch.dict(
			sys.modules,
			{
				"frappe": self.framework,
				"press_tr": SimpleNamespace(),
				"press_tr.press_identity": SimpleNamespace(operators=self.operators),
				"press_tr.press_identity.operators": self.operators,
			},
		):
			spec.loader.exec_module(self.policy)

	def route(self, module, name, arguments=None, payload=None):
		self.framework.local.press_request_target = (
			SimpleNamespace(__module__=module, __name__=name),
			arguments or {},
		)
		self.framework.form_dict = payload or {}

	def test_rest_v1_v2_and_shared_records_are_denied(self):
		for module in ["frappe.api.v1", "frappe.api.v2"]:
			for name in ["create_doc", "update_doc", "delete_doc", "execute_doc_method"]:
				with self.subTest(module=module, name=name):
					self.route(module, name, {"doctype": "Invoice"})
					with self.assertRaises(PermissionError):
						self.policy.guard_request()

	def test_generic_rpc_payload_shapes_are_denied(self):
		cases = [
			("frappe.client", "insert", {"doc": '{"doctype":"Invoice"}'}),
			(
				"frappe.client",
				"insert_many",
				{"docs": '[{"doctype":"Team"},{"doctype":"Balance Transaction"}]'},
			),
			("frappe.client", "set_value", {"doctype": "Invoice", "name": "fixture"}),
			("frappe.desk.form.save", "savedocs", {"doc": '{"doctype":"Invoice"}', "action": "Submit"}),
			("frappe.handler", "run_doc_method", {"docs": '{"doctype":"Invoice"}', "method": "submit"}),
			("frappe.api.v2", "run_doc_method", {"document": {"doctype": "Invoice"}}),
			("frappe.model.workflow", "apply_workflow", {"doc": {"doctype": "Invoice"}}),
			(
				"frappe.desk.doctype.bulk_update.bulk_update",
				"submit_cancel_or_update_docs",
				{"doctype": "Invoice"},
			),
			("frappe.share", "add", {"doctype": "Invoice", "write": 1}),
		]
		for module, name, payload in cases:
			with self.subTest(module=module, name=name):
				self.route(module, name, payload=payload)
				with self.assertRaises(PermissionError):
					self.policy.guard_request()

	def test_import_resolves_protected_reference(self):
		self.route(
			"frappe.core.doctype.data_import.data_import",
			"form_start_import",
			payload={"data_import": "fixture-import"},
		)
		self.framework.db.get_value.return_value = "Invoice"
		with self.assertRaises(PermissionError):
			self.policy.guard_request()

	def table_meta(self, tables):
		# tables maps a parent DocType to the child DocTypes of its Table fields, custom fields included.
		def meta(doctype):
			fields = [SimpleNamespace(options=child) for child in tables.get(doctype, [])]
			children = {child for listed in tables.values() for child in listed}
			return SimpleNamespace(istable=doctype in children, get_table_fields=lambda: fields)

		self.framework.get_meta.side_effect = meta

	def test_child_record_cannot_bypass_financial_guard(self):
		self.route("frappe.client", "set_value", payload={"doctype": "Invoice Item", "name": "row"})
		self.table_meta({"Invoice": ["Invoice Item"]})
		self.framework.db.get_all.return_value = []
		with self.assertRaises(PermissionError):
			self.policy.guard_request()

	def test_existing_row_uses_its_stored_parent(self):
		# AJA-3485: a child table can be shared. The stored parent decides, not the table definition.
		self.table_meta({"Invoice": ["Shared Row"], "ToDo": ["Shared Row"]})
		self.route("frappe.client", "set_value", payload={"doctype": "Shared Row", "name": "todo-row"})
		self.framework.db.get_all.return_value = [{"name": "todo-row", "parenttype": "ToDo"}]
		self.policy.guard_request()
		self.framework.throw.assert_not_called()
		self.route("frappe.client", "set_value", payload={"doctype": "Shared Row", "name": "invoice-row"})
		self.framework.db.get_all.return_value = [{"name": "invoice-row", "parenttype": "Invoice"}]
		with self.assertRaises(PermissionError):
			self.policy.guard_request()

	def test_shared_row_cannot_move_or_hide_behind_another_row(self):
		# A stored ToDo parent does not help when the request rewrites the parent or nests another row.
		self.table_meta({"Invoice": ["Shared Row"], "ToDo": ["Shared Row"]})
		self.framework.db.get_all.return_value = [{"name": "todo-row", "parenttype": "ToDo"}]
		for payload in [
			{"doctype": "Shared Row", "name": "todo-row", "fieldname": "parent", "value": "fixture-invoice"},
			{"doctype": "Shared Row", "name": "todo-row", "fieldname": '{"parenttype": "Invoice"}'},
			{"doctype": "Shared Row", "name": "todo-row", "doc": {"doctype": "Shared Row", "name": "other"}},
		]:
			with self.subTest(payload=payload):
				self.route("frappe.client", "set_value", payload=payload)
				with self.assertRaises(PermissionError):
					self.policy.guard_request()

	def test_document_update_cannot_move_shared_row_under_financial_record(self):
		# AJA-3485: a document update can send the parent link in the body, outside fieldname.
		self.table_meta({"Invoice": ["Shared Row"], "ToDo": ["Shared Row"]})
		self.framework.db.get_all.return_value = [{"name": "todo-row", "parenttype": "ToDo"}]
		row = {"doctype": "Shared Row", "name": "todo-row"}
		for module, name, arguments, payload in [
			("frappe.api.v2", "update_doc", row, {"parent": "fixture-invoice"}),
			("frappe.api.v1", "update_doc", row, {"data": '{"parent": "fixture-invoice"}'}),
			("frappe.client", "save", {}, {"doc": {**row, "parentfield": "items"}}),
			("frappe.client", "save", {}, {**row, "parent": "fixture-invoice"}),
		]:
			with self.subTest(module=module, name=name, payload=payload):
				self.route(module, name, arguments, payload)
				with self.assertRaises(PermissionError):
					self.policy.guard_request()

	def test_nested_row_uses_its_own_stored_parent(self):
		# AJA-3485: frappe.client.save sends the row inside doc. That row is judged by its own stored parent.
		self.table_meta({"Invoice": ["Shared Row"], "ToDo": ["Shared Row"]})
		payload = {"doc": {"doctype": "Shared Row", "name": "shared-row", "description": "changed"}}
		self.route("frappe.client", "save", payload=payload)
		self.framework.db.get_all.return_value = [{"name": "shared-row", "parenttype": "ToDo"}]
		self.policy.guard_request()
		self.framework.throw.assert_not_called()
		self.framework.db.get_all.return_value = [{"name": "shared-row", "parenttype": "Invoice"}]
		with self.assertRaises(PermissionError):
			self.policy.guard_request()

	def test_field_that_only_starts_with_parent_is_not_a_move(self):
		# AJA-3485: only parent, parenttype and parentfield link a row to its parent.
		self.table_meta({"Invoice": ["Shared Row"], "ToDo": ["Shared Row"]})
		self.framework.db.get_all.return_value = [{"name": "todo-row", "parenttype": "ToDo"}]
		row = {"doctype": "Shared Row", "name": "todo-row"}
		for payload in [
			{**row, "fieldname": "parent_notes", "value": "note"},
			{**row, "fieldname": '{"parent_notes": "note"}'},
			{**row, "parent_notes": "note"},
			{"doc": {**row, "parent_notes": "note"}},
		]:
			with self.subTest(payload=payload):
				self.route("frappe.client", "set_value", payload=payload)
				self.policy.guard_request()
		self.framework.throw.assert_not_called()

	def test_declared_parent_type_decides_for_new_rows(self):
		self.table_meta({"Invoice": ["Shared Row"], "ToDo": ["Shared Row"]})
		self.framework.db.get_all.return_value = []
		self.route(
			"frappe.client",
			"insert",
			payload={"doc": {"doctype": "Shared Row", "parent": "todo", "parenttype": "ToDo"}},
		)
		self.policy.guard_request()
		self.framework.throw.assert_not_called()
		self.route(
			"frappe.client",
			"insert",
			payload={"doc": {"doctype": "Shared Row", "parent": "fixture-invoice", "parenttype": "Invoice"}},
		)
		with self.assertRaises(PermissionError):
			self.policy.guard_request()

	def test_missing_name_does_not_hide_stored_financial_row(self):
		# AJA-3485: one unknown name in a batch must not discard the stored invoice link of another row.
		self.table_meta({"Invoice": ["Shared Row"], "ToDo": ["Shared Row"]})
		self.framework.db.get_all.return_value = [{"name": "invoice-row", "parenttype": "Invoice"}]
		for payload in [
			{"doctype": "Shared Row", "names": ["invoice-row", "missing-row"], "parenttype": "ToDo"},
			{"doctype": "Shared Row", "names": ["invoice-row", "missing-row"]},
		]:
			with self.subTest(payload=payload):
				self.route("frappe.client", "delete", payload=payload)
				with self.assertRaises(PermissionError):
					self.policy.guard_request()

	def test_batch_without_financial_rows_keeps_working(self):
		# AJA-3485: a Sales Order carries its rows in items. Those rows are not names of child records.
		self.table_meta({"Invoice": ["Invoice Item"], "Sales Order": ["Sales Order Item"]})
		self.framework.db.get_all.return_value = []
		docs = [
			{"doctype": "Sales Order", "items": [{"item_code": "fixture-item", "qty": 1}]},
			{"doctype": "Sales Order Item", "parent": "fixture-order", "parenttype": "Sales Order"},
		]
		self.route("frappe.client", "insert_many", payload={"docs": json.dumps(docs)})
		self.policy.guard_request()
		self.framework.throw.assert_not_called()

	def test_free_text_that_looks_like_json_does_not_block_unrelated_saves(self):
		# AJA-3485: a text field can hold "[draft]". Text that is not JSON is not a document.
		for payload in [
			{"doc": {"doctype": "ToDo", "data": "[draft]", "args": "{note"}},
			{"doctype": "ToDo", "name": "fixture-todo", "fieldname": "{note", "value": "x"},
			{"doc": '{"doctype": "ToDo", "data": "[draft]"}'},
		]:
			with self.subTest(payload=payload):
				self.route("frappe.client", "save", payload=payload)
				self.policy.guard_request()
		self.framework.throw.assert_not_called()

	def test_document_fields_named_like_parameters_are_plain_values(self):
		# AJA-3485: a saved document can have its own data or args field. Its value is text, not a document.
		for payload in [
			{"doc": {"doctype": "Custom Note", "data": '{"doctype": "Invoice"}'}},
			{"doc": {"doctype": "Custom Note", "args": {"doctype": "Balance Transaction"}}},
			{"docs": [{"doctype": "Custom Note", "document": {"parenttype": "Invoice"}}]},
		]:
			with self.subTest(payload=payload):
				self.route("frappe.client", "save", payload=payload)
				self.policy.guard_request()
		self.framework.throw.assert_not_called()
		# The request parameters still carry documents.
		self.route("frappe.client", "save", payload={"doc": {"data": '{"doctype": "Invoice"}'}})
		with self.assertRaises(PermissionError):
			self.policy.guard_request()

	def test_rest_body_is_the_fields_of_the_route_document(self):
		# AJA-3485: a REST create or update body holds the fields of the route's document.
		# A field named data or doc keeps its text. It is not a second document.
		note = {"doctype": "Custom Note", "name": "fixture-note"}
		for module, name, payload in [
			("frappe.api.v2", "update_doc", {"data": '{"doctype": "Invoice"}'}),
			("frappe.api.v2", "create_doc", {"doc": {"doctype": "Invoice"}, "args": '{"dt": "Invoice"}'}),
			("frappe.api.v1", "update_doc", {"data": '{"data": "{\\"doctype\\": \\"Invoice\\"}"}'}),
			("frappe.api.v1", "create_doc", {"data": '{"doc": {"doctype": "Balance Transaction"}}'}),
		]:
			with self.subTest(module=module, name=name, payload=payload):
				self.route(module, name, note, payload)
				self.policy.guard_request()
		self.framework.throw.assert_not_called()
		# Link fields in the body are still checked, in v2 and inside the v1 data body.
		file = {"doctype": "File", "name": "fixture-file"}
		self.framework.db.get_value.return_value = None
		for module, payload in [
			("frappe.api.v2", {"attached_to_doctype": "Invoice"}),
			("frappe.api.v1", {"data": '{"attached_to_doctype": "Balance Transaction"}'}),
		]:
			with self.subTest(module=module, payload=payload):
				self.route(module, "update_doc", file, payload)
				with self.assertRaises(PermissionError):
					self.policy.guard_request()

	def test_rest_body_fields_are_not_record_names(self):
		# AJA-3485: in a REST body, items or names are fields of the route's record. The name comes from the route.
		file = {"doctype": "File", "name": "fixture-file"}
		self.framework.db.get_value.return_value = None
		for module, payload in [
			("frappe.api.v2", {"items": "draft", "names": 3, "dn": ["x"]}),
			("frappe.api.v1", {"data": '{"items": "draft", "docnames": {"a": 1}}'}),
		]:
			with self.subTest(module=module, payload=payload):
				self.route(module, "update_doc", file, payload)
				self.policy.guard_request()
		self.framework.throw.assert_not_called()
		# The stored attachment of the route's file is still checked.
		self.framework.db.get_value.return_value = "Invoice"
		self.route("frappe.api.v2", "update_doc", file, {"items": "draft"})
		with self.assertRaises(PermissionError):
			self.policy.guard_request()

	def test_custom_table_field_on_financial_record_is_protected(self):
		# AJA-3485: a Custom Field adds the table. DocField does not list it, but the meta does.
		self.table_meta({"Invoice": ["Custom Row"]})
		self.framework.db.exists.return_value = False
		self.framework.db.get_all.return_value = []
		self.route("frappe.client", "insert", payload={"doc": {"doctype": "Custom Row"}})
		with self.assertRaises(PermissionError):
			self.policy.guard_request()

	def test_internal_team_subscription_and_payment_paths_remain_available(self):
		for module in ["press.api.account", "press.api.saas", "press.api.billing"]:
			self.route(module, "create", payload={"doctype": "Invoice"})
			self.policy.guard_request()

	def test_read_only_and_unrelated_documents_keep_framework_permissions(self):
		self.route("frappe.client", "get_list", payload={"doctype": "Invoice"})
		self.policy.guard_request()
		self.route("frappe.client", "save", payload={"doc": {"doctype": "ToDo"}})
		self.policy.guard_request()

	def test_billing_operator_still_requires_registered_human(self):
		self.route("frappe.client", "submit", payload={"doc": {"doctype": "Invoice"}})
		self.framework.session.user = "billing@example.test"
		self.operators.accounts.return_value = {"billing@example.test": {}}
		self.framework.get_roles.return_value = ["Press Ops Billing"]
		self.policy.guard_request()
		# The operator hook has already checked and recorded this request once.
		self.operators.guard_request.assert_not_called()
		self.operators.audit.assert_called_once_with("financial_request", privileged_support=False)

	def test_financial_audit_records_support_role(self):
		# AJA-3485: operator_request and financial_request must agree on the support role.
		self.route("frappe.client", "submit", payload={"doc": {"doctype": "Invoice"}})
		self.framework.session.user = "billing@example.test"
		self.operators.accounts.return_value = {"billing@example.test": {}}
		self.framework.get_roles.return_value = ["Press Ops Billing", "Press Support Agent"]
		self.policy.guard_request()
		self.operators.audit.assert_called_once_with("financial_request", privileged_support=True)

	def test_desk_can_open_financial_records_without_billing_role(self):
		# The desk form and list views only read. A support agent and Administrator must still open them.
		reads = [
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
		]
		for user in ["support@example.test", "Administrator"]:
			self.framework.session.user = user
			for module, name in reads:
				with self.subTest(user=user, module=module, name=name):
					self.route(module, name, payload={"doctype": "Invoice", "name": "fixture-invoice"})
					self.policy.guard_request()
		self.framework.throw.assert_not_called()

	def test_desk_read_name_in_another_module_stays_closed(self):
		# The desk read list is bound to the module. A write module cannot borrow a read name.
		for module, name in [
			("frappe.desk.form.save", "getdoc"),
			("frappe.client", "search_link"),
			("frappe.desk.listview", "set_list_settings"),
			("frappe.desk.form.linked_with", "cancel_all_linked_docs"),
			("frappe.desk.reportview", "delete_items"),
		]:
			with self.subTest(module=module, name=name):
				self.route(module, name, payload={"doctype": "Invoice", "name": "fixture-invoice"})
				with self.assertRaises(PermissionError):
					self.policy.guard_request()

	def test_generic_reads_stay_open_in_their_own_module(self):
		# AJA-3485: each generic read is bound to the Frappe 16 module that defines it.
		reads = [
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
			("frappe.api.v1", "read_doc"),
			("frappe.api.v2", "document_list"),
			("frappe.api.v2", "read_doc"),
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
		]
		for module, name in reads:
			with self.subTest(module=module, name=name):
				self.route(
					module, name, {"doctype": "Invoice"}, {"doctype": "Invoice", "name": "fixture-invoice"}
				)
				self.policy.guard_request()
		self.framework.throw.assert_not_called()

	def test_read_name_in_another_module_stays_closed(self):
		# AJA-3485: a write function that shares a read name must not skip the billing check.
		for module, name in [
			("frappe.custom.doctype.customize_form.customize_form", "get"),
			("frappe.desk.form.save", "get_value"),
			("frappe.model.rename_doc", "get_list"),
			("frappe.desk.doctype.todo.todo", "get_permission"),
			("press.api.client", "get_count"),
			("frappe.client", "read_doc"),
			("frappe.share", "copy_doc"),
		]:
			with self.subTest(module=module, name=name):
				self.route(module, name, payload={"doctype": "Invoice", "name": "fixture-invoice"})
				with self.assertRaises(PermissionError):
					self.policy.guard_request()

	def test_existing_file_cannot_write_linked_financial_field(self):
		self.route(
			"frappe.client",
			"set_value",
			payload={"doctype": "File", "name": "fixture-file", "fieldname": "is_private", "value": 1},
		)
		self.framework.db.get_value.return_value = "Invoice"
		with self.assertRaises(PermissionError):
			self.policy.guard_request()

	def test_file_target_requires_string_names(self):
		# Numeric SQL comparison can select a string File name. Never skip that target.
		for key in ("name", "docname", "dn", "old_name"):
			with self.subTest(key=key):
				self.route("frappe.client", "set_value", payload={"doctype": "File", key: 0})
				with self.assertRaises(PermissionError):
					self.policy.guard_request()
		for key in ("names", "docnames", "items"):
			for batch in (["fixture-file", 0], '["fixture-file", 0]', 0):
				with self.subTest(key=key, batch=batch):
					self.route("frappe.client", "delete", payload={"doctype": "File", key: batch})
					with self.assertRaises(PermissionError):
						self.policy.guard_request()

	def test_new_attachment_to_financial_record_is_protected(self):
		self.route(
			"frappe.handler", "upload_file", payload={"doctype": "Invoice", "docname": "fixture-invoice"}
		)
		with self.assertRaises(PermissionError):
			self.policy.guard_request()
		self.route(
			"frappe.client",
			"insert",
			payload={
				"doc": {
					"doctype": "File",
					"attached_to_doctype": "Invoice",
					"attached_to_name": "fixture-invoice",
				}
			},
		)
		with self.assertRaises(PermissionError):
			self.policy.guard_request()

	def test_customer_can_open_own_invoice_payment_link(self):
		# Press dashboard opens this GET link; Press itself checks invoice ownership.
		link = {"dt": "Invoice", "dn": "fixture-invoice", "method": "stripe_payment_url"}
		self.route("press.api.client", "run_doc_method", link, dict(link))
		self.policy.guard_request()
		self.framework.throw.assert_not_called()

	def test_payment_link_exception_covers_only_that_invoice_method(self):
		base = {"dt": "Invoice", "dn": "fixture-invoice", "method": "stripe_payment_url"}
		cases = [
			("press.api.client", "run_doc_method", {**base, "method": "submit"}),
			("press.api.client", "run_doc_method", {**base, "dt": "Balance Transaction"}),
			("press.api.client", "run_doc_method", {**base, "args": {"doctype": "Invoice"}}),
			("frappe.handler", "run_doc_method", base),
			("frappe.api.v2", "execute_doc_method", {**base, "doctype": "Invoice"}),
		]
		for module, name, arguments in cases:
			with self.subTest(module=module, name=name, arguments=arguments):
				self.route(module, name, arguments, dict(arguments))
				with self.assertRaises(PermissionError):
					self.policy.guard_request()
		# A payload that disagrees with the resolved arguments is not the payment link.
		self.route("press.api.client", "run_doc_method", base, {**base, "method": "cancel"})
		with self.assertRaises(PermissionError):
			self.policy.guard_request()

	def test_file_type_and_name_are_resolved_across_route_and_body(self):
		# AJA-3446: the route can carry the File type while the body carries its name, or the reverse.
		self.framework.db.get_value.return_value = "Invoice"
		for arguments, payload in [
			({"doctype": "File"}, {"name": "fixture-file", "fieldname": "is_private", "value": 1}),
			({"name": "fixture-file"}, {"doctype": "File", "fieldname": "is_private", "value": 1}),
			({"dt": "File"}, {"docnames": ["fixture-file"]}),
		]:
			with self.subTest(arguments=arguments, payload=payload):
				self.route("frappe.client", "set_value", arguments, payload)
				with self.assertRaises(PermissionError):
					self.policy.guard_request()

	def test_set_value_cannot_attach_file_to_financial_record(self):
		# AJA-3485: the new attachment target arrives through fieldname and value, not as a key.
		self.framework.db.get_value.return_value = None
		file = {"doctype": "File", "name": "fixture-file"}
		for arguments, payload in [
			({}, {**file, "fieldname": "attached_to_doctype", "value": "Invoice"}),
			({}, {**file, "fieldname": {"attached_to_doctype": "Balance Transaction"}}),
			({}, {**file, "fieldname": '{"attached_to_doctype": "Invoice", "attached_to_name": "x"}'}),
			(file, {"fieldname": "attached_to_doctype", "value": "Invoice"}),
		]:
			with self.subTest(arguments=arguments, payload=payload):
				self.route("frappe.client", "set_value", arguments, payload)
				with self.assertRaises(PermissionError):
					self.policy.guard_request()
		self.route(
			"frappe.client",
			"set_value",
			payload={**file, "fieldname": "attached_to_doctype", "value": "ToDo"},
		)
		self.policy.guard_request()

	def test_clearing_file_link_checks_only_the_stored_link(self):
		# AJA-3485: an empty attached_to_doctype clears the link. It is not a document type.
		self.framework.get_meta.side_effect = lambda doctype: (
			SimpleNamespace(istable=False) if doctype else refuse("DocType  not found", LookupError)
		)
		payload = {"doctype": "File", "name": "fixture-file", "fieldname": "attached_to_doctype", "value": ""}
		self.route("frappe.client", "set_value", payload=payload)
		self.framework.db.get_value.return_value = None
		self.policy.guard_request()
		self.framework.db.get_value.return_value = "Invoice"
		with self.assertRaises(PermissionError):
			self.policy.guard_request()

	def test_split_file_names_must_be_strings(self):
		self.route("frappe.client", "set_value", {"doctype": "File"}, {"name": 0})
		with self.assertRaises(PermissionError):
			self.policy.guard_request()
