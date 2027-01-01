# SPDX-License-Identifier: MIT
"""CC-P403: synthetic test-site adapter and sandbox selector for bench and stand-in runs."""

from __future__ import annotations

import unittest
from contextlib import ExitStack
from unittest.mock import patch

from platform_core.tests.cc_p403_runtime import (
	REAL_FRAPPE,
	collection_api,
	collection_mod,
	company_limit_mod,
	frappe_mod,
)
from platform_core.tests.cc_p403_stand_in_sandbox import CCP403StandInSandbox


class CCP403BenchSandbox:
	"""Real bench site adapter (`test-cc-p403.localhost`) using synthetic DocType and records."""

	SCOPE_DOCTYPE = "CC P403 Access Scope"
	DOCTYPE = "CC P403 Directory Entry"
	READER_ROLE = "CC P403 Reader"
	PRIVILEGED_ROLE = "CC P403 Privileged"
	READER_USER = "cc-p403-reader@example.test"
	PRIVILEGED_USER = "cc-p403-privileged@example.test"

	def __init__(
		self,
		test_case: unittest.TestCase,
		records: list[dict],
		*,
		allowed_scopes_by_user: dict[str, set[str]] | None = None,
	):
		if not getattr(frappe_mod.conf, "allow_tests", False):
			raise RuntimeError("Refusing to run CC-P403 synthetic fixtures when allow_tests is disabled.")
		self._test_case = test_case
		self.allowed_scopes_by_user = dict(allowed_scopes_by_user or {})
		self.executed_queries = 0
		self.rows_materialized = 0
		self._created_names: list[str] = []
		self._created_user_perms: list[str] = []
		self._ensure_schema()
		self._seed_records(records)
		self._configure_user_permissions()

	def _ensure_schema(self) -> None:
		frappe_mod.set_user("Administrator")
		for role_name in (self.READER_ROLE, self.PRIVILEGED_ROLE):
			if not frappe_mod.db.exists("Role", role_name):
				frappe_mod.get_doc({"doctype": "Role", "role_name": role_name, "desk_access": 0}).insert(
					ignore_permissions=True
				)
		if not frappe_mod.db.exists("DocType", self.SCOPE_DOCTYPE):
			frappe_mod.get_doc(
				{
					"doctype": "DocType",
					"name": self.SCOPE_DOCTYPE,
					"module": "Shell",
					"custom": 1,
					"autoname": "field:scope_code",
					"fields": [
						{
							"fieldname": "scope_code",
							"fieldtype": "Data",
							"label": "Scope Code",
							"reqd": 1,
							"unique": 1,
							"description": "Synthetic access scope identifier.",
						}
					],
					"permissions": [
						{"role": self.READER_ROLE, "read": 1},
						{"role": self.PRIVILEGED_ROLE, "read": 1, "write": 1, "create": 1},
					],
				}
			).insert(ignore_permissions=True)
		if frappe_mod.db.exists("DocType", self.DOCTYPE):
			existing_meta = frappe_mod.get_meta(self.DOCTYPE)
			scope_field = existing_meta.get_field("access_scope")
			hidden_field = existing_meta.get_field("hidden_note")
			if getattr(scope_field, "fieldtype", None) != "Link" or hidden_field is None:
				frappe_mod.delete_doc("DocType", self.DOCTYPE, force=True, ignore_permissions=True)
		if not frappe_mod.db.exists("DocType", self.DOCTYPE):
			frappe_mod.get_doc(
				{
					"doctype": "DocType",
					"name": self.DOCTYPE,
					"module": "Shell",
					"custom": 1,
					"autoname": "field:entry_code",
					"title_field": "title",
					"fields": [
						{
							"fieldname": "entry_code",
							"fieldtype": "Data",
							"label": "Entry Code",
							"reqd": 1,
							"unique": 1,
							"description": "Synthetic deterministic identifier for CC-P403.",
						},
						{
							"fieldname": "title",
							"fieldtype": "Data",
							"label": "Title",
							"in_list_view": 1,
							"description": "Synthetic Turkish display title.",
						},
						{
							"fieldname": "department",
							"fieldtype": "Data",
							"label": "Department",
							"in_list_view": 1,
							"description": "Synthetic department filter column.",
						},
						{
							"fieldname": "access_scope",
							"fieldtype": "Link",
							"options": self.SCOPE_DOCTYPE,
							"label": "Access Scope",
							"in_list_view": 1,
							"description": "Synthetic row permission scope.",
						},
						{
							"fieldname": "hidden_note",
							"fieldtype": "Data",
							"label": "Hidden Note",
							"hidden": 1,
							"description": "Hidden permlevel-0 synthetic field.",
						},
						{
							"fieldname": "internal_note",
							"fieldtype": "Data",
							"label": "Internal Note",
							"permlevel": 1,
							"description": "Privileged-only synthetic field.",
						},
						{
							"fieldname": "masked_code",
							"fieldtype": "Data",
							"label": "Masked Code",
							"mask": 1,
							"description": "Masked synthetic field.",
						},
						{
							"fieldname": "tax_identity",
							"fieldtype": "Data",
							"label": "Tax Identity",
							"description": "Sensitivity-masked synthetic field.",
						},
						{
							"fieldname": "audit_only_tag",
							"fieldtype": "Data",
							"label": "Audit Only Tag",
							"description": "Export-only purpose synthetic field.",
						},
					],
					"permissions": [
						{"role": self.READER_ROLE, "read": 1, "write": 0, "create": 0},
						{"role": self.PRIVILEGED_ROLE, "read": 1, "write": 1, "create": 1},
						{"role": self.PRIVILEGED_ROLE, "permlevel": 1, "read": 1, "write": 1},
					],
				}
			).insert(ignore_permissions=True)
		for email, roles in (
			(self.READER_USER, [self.READER_ROLE]),
			(self.PRIVILEGED_USER, [self.READER_ROLE, self.PRIVILEGED_ROLE]),
		):
			if not frappe_mod.db.exists("User", email):
				frappe_mod.get_doc(
					{
						"doctype": "User",
						"email": email,
						"first_name": "Synthetic",
						"last_name": "Tester",
						"language": "tr",
						"user_type": "Website User",
						"send_welcome_email": 0,
						"roles": [{"role": role_name} for role_name in roles],
					}
				).insert(ignore_permissions=True)
			else:
				frappe_mod.db.set_value("User", email, "language", "tr", update_modified=False)
		frappe_mod.clear_cache(doctype=self.DOCTYPE)
		frappe_mod.clear_cache(user=self.READER_USER)

	def _configure_user_permissions(self) -> None:
		frappe_mod.set_user("Administrator")
		frappe_mod.db.delete("User Permission", {"allow": self.SCOPE_DOCTYPE})
		for account, scopes in self.allowed_scopes_by_user.items():
			for scope_code in sorted(scopes):
				if not frappe_mod.db.exists(self.SCOPE_DOCTYPE, scope_code):
					frappe_mod.get_doc({"doctype": self.SCOPE_DOCTYPE, "scope_code": scope_code}).insert(
						ignore_permissions=True
					)
				perm_doc = frappe_mod.get_doc(
					{
						"doctype": "User Permission",
						"user": account,
						"allow": self.SCOPE_DOCTYPE,
						"for_value": scope_code,
						"apply_to_all_doctypes": 1,
					}
				).insert(ignore_permissions=True)
				self._created_user_perms.append(perm_doc.name)
			frappe_mod.clear_cache(user=account)

	def _seed_records(self, records: list[dict]) -> None:
		from frappe.utils import now_datetime

		frappe_mod.set_user("Administrator")
		frappe_mod.db.delete(self.DOCTYPE)
		seen_scopes = {str(row.get("access_scope", "public")) for row in records}
		for scope_code in sorted(seen_scopes):
			if not frappe_mod.db.exists(self.SCOPE_DOCTYPE, scope_code):
				frappe_mod.get_doc({"doctype": self.SCOPE_DOCTYPE, "scope_code": scope_code}).insert(
					ignore_permissions=True
				)
		now_ts = now_datetime()
		columns = [
			"name",
			"creation",
			"modified",
			"owner",
			"modified_by",
			"entry_code",
			"title",
			"department",
			"access_scope",
			"hidden_note",
			"internal_note",
			"masked_code",
			"tax_identity",
			"audit_only_tag",
		]
		values = []
		for row in records:
			rec_name = str(row["name"])
			self._created_names.append(rec_name)
			values.append(
				(
					rec_name,
					row.get("creation", now_ts),
					row.get("modified", now_ts),
					"Administrator",
					"Administrator",
					rec_name,
					row.get("title"),
					row.get("department", "Operasyon"),
					row.get("access_scope", "public"),
					row.get("hidden_note", "gizli-sira"),
					row.get("internal_note", "gizli-not"),
					row.get("masked_code", "M-991"),
					row.get("tax_identity", "90000000142"),
					row.get("audit_only_tag", "EXP-ONLY"),
				)
			)
		if values:
			frappe_mod.db.bulk_insert(self.DOCTYPE, columns, values)
		self._test_case.addCleanup(self._cleanup_records)

	def _cleanup_records(self) -> None:
		frappe_mod.set_user("Administrator")
		if self._created_user_perms:
			frappe_mod.db.delete("User Permission", {"name": ("in", self._created_user_perms)})
			frappe_mod.clear_cache(user=self.READER_USER)
		if self._created_names:
			frappe_mod.db.delete(self.DOCTYPE, {"name": ("in", self._created_names)})

	def reset_counters(self) -> None:
		self.executed_queries = 0
		self.rows_materialized = 0

	def call_list_records(self, user: str | None = None, *, observer=None, **query_params) -> list[dict]:
		active_user = user or self.READER_USER
		params = {"doctype": self.DOCTYPE, **query_params}
		previous_user = getattr(frappe_mod.session, "user", "Administrator")
		previous_form = dict(getattr(frappe_mod, "form_dict", {}) or {})
		base_conf = dict(getattr(frappe_mod, "conf", {}) or {})
		patched_conf = {
			**base_conf,
			"shell_field_sensitivity": {
				self.DOCTYPE: {
					"tax_identity": {
						"visible_tail_digits": 2,
						"unmasked_roles": [self.PRIVILEGED_ROLE],
					}
				}
			},
			"shell_field_purposes": {
				self.DOCTYPE: {
					"audit_only_tag": ["export"],
				}
			},
		}
		real_sql = frappe_mod.db.sql
		target_table = f"`tab{self.DOCTYPE}`"

		def counting_sql(query, *args, **kwargs):
			rows = real_sql(query, *args, **kwargs)
			is_target_select = (
				isinstance(query, str)
				and target_table in query
				and query.lstrip().upper().startswith("SELECT")
			)
			if is_target_select:
				self.executed_queries += 1
				if isinstance(rows, (list, tuple)):
					self.rows_materialized += len(rows)
			return rows

		frappe_mod.set_user(active_user)
		frappe_mod.local.form_dict = frappe_mod._dict(params)
		frappe_mod.form_dict = frappe_mod.local.form_dict
		try:
			with ExitStack() as stack:
				stack.enter_context(patch.dict(frappe_mod.conf, patched_conf, clear=False))
				stack.enter_context(patch.object(collection_api, "require_session", return_value=active_user))
				stack.enter_context(patch.object(company_limit_mod, "enforce", lambda *_a, **_k: None))
				stack.enter_context(patch.object(frappe_mod.db, "sql", counting_sql))
				if observer is not None and hasattr(collection_mod, "use_list_page_observer"):
					stack.enter_context(collection_mod.use_list_page_observer(observer))
				entry = getattr(collection_api.list_records, "__wrapped__", collection_api.list_records)
				while hasattr(entry, "__wrapped__"):
					entry = entry.__wrapped__
				return entry()
		finally:
			frappe_mod.local.form_dict = frappe_mod._dict(previous_form)
			frappe_mod.form_dict = frappe_mod.local.form_dict
			frappe_mod.set_user(previous_user)


def _make_sandbox(
	test_case: unittest.TestCase,
	records: list[dict],
	*,
	allowed_scopes_by_user: dict[str, set[str]] | None = None,
):
	if REAL_FRAPPE:
		return CCP403BenchSandbox(
			test_case,
			records,
			allowed_scopes_by_user=allowed_scopes_by_user,
		)
	return CCP403StandInSandbox(
		records,
		allowed_scopes_by_user=allowed_scopes_by_user,
	)
