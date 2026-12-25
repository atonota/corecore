# SPDX-License-Identifier: MIT
"""CC-115: suggest an accessible target record for a reference field.

Expected behaviour comes from task CC-115:

- Accessible candidates are discovered on the server under the current company site and user.
- The model suggestion is strictly constrained to those server-discovered candidates.
- CC-115-A ("two visible candidates"): the selected record is one of the permitted identifiers.
- CC-115-B ("record number belonging to another company"): a forbidden or foreign record identifier
  is never returned.
- Out of scope guardrails: raw record text is never written to logs, and a model suggestion never
  mutates or saves a record directly.

Each test builds its own isolated cc-115 company site and calls the SDK product entry points
`platform_core.sdk.suggest_reference`, `platform_core.sdk.preview` and `platform_core.sdk.schema`.
Only the Frappe boundary and the model gateway call are represented by test doubles.
"""

from __future__ import annotations

import importlib
import json
import logging
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))


def _make_field(
	fieldname: str,
	fieldtype: str,
	*,
	options: str = "",
	label: str | None = None,
	hidden: int = 0,
	read_only: int = 0,
	permlevel: int = 0,
):
	return SimpleNamespace(
		fieldname=fieldname,
		fieldtype=fieldtype,
		options=options,
		label=label or fieldname.replace("_", " ").title(),
		description=f"Field {fieldname}.",
		reqd=0,
		hidden=hidden,
		read_only=read_only,
		permlevel=permlevel,
	)


class _SandboxMeta:
	"""Minimal Frappe Meta stand-in for one isolated cc-115 DocType."""

	def __init__(
		self,
		name: str,
		fields: list[SimpleNamespace],
		*,
		title_field: str | None = "title",
		readable_levels: tuple[int, ...] = (0,),
		writable_levels: tuple[int, ...] = (0,),
		istable: bool = False,
		issingle: bool = False,
	):
		self.name = name
		self.module = "CC115 Arena"
		self.custom = True
		self.istable = istable
		self.issingle = issingle
		self.is_submittable = False
		self.title_field = title_field
		self.fields = list(fields)
		self._readable_levels = set(readable_levels)
		self._writable_levels = set(writable_levels)

	def get_field(self, fieldname: str):
		return next((entry for entry in self.fields if entry.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, permission_type: str = "read") -> list[str]:
		levels = self._readable_levels if permission_type == "read" else self._writable_levels
		return [
			entry.fieldname
			for entry in self.fields
			if entry.fieldtype not in ("Table", "Table MultiSelect") and (entry.permlevel or 0) in levels
		]

	def get_permlevel_access(self, permission_type: str = "read") -> list[int]:
		return sorted(self._readable_levels if permission_type == "read" else self._writable_levels)

	def get_table_fields(self) -> list[SimpleNamespace]:
		return [entry for entry in self.fields if entry.fieldtype in ("Table", "Table MultiSelect")]


class _SandboxDocument:
	"""In-memory record on one cc-115 company site."""

	def __init__(self, doctype: str, name: str, *, modified: str = "2026-12-25 07:40:00", **attributes):
		self.doctype = doctype
		self.name = name
		self.modified = modified
		self._attributes = dict(attributes)
		for key, entry in attributes.items():
			setattr(self, key, entry)
		self.save = Mock(side_effect=AssertionError("Model suggestion must never save a record"))

	def get(self, key: str, default=None):
		return getattr(self, key, self._attributes.get(key, default))


class CC115CompanySite:
	"""One isolated company Frappe site with its own database, permissions and model gateway."""

	def __init__(
		self,
		*,
		site_name: str,
		session_user: str,
		site_config: dict | None = None,
		gateway_choice: str | dict | Exception | None = None,
	):
		self.site_name = site_name
		self.session_user = session_user
		self.site_config = dict(site_config or {})
		self.gateway_choice = gateway_choice
		self.metas: dict[str, _SandboxMeta] = {}
		self.records: dict[str, dict[str, dict]] = {}
		self.doctype_permissions: dict[tuple[str, str, str], bool] = {}
		self.record_readers: dict[tuple[str, str], set[str]] = {}
		self.record_writers: dict[tuple[str, str], set[str]] = {}
		self.gateway_calls: list[dict] = []
		self.error_logs: list[dict] = []
		self.permission_checks: list[tuple] = []

	def register_doctype(self, meta: _SandboxMeta, *, readers: tuple[str, ...] = (), writers: tuple[str, ...] = ()):
		self.metas[meta.name] = meta
		self.records.setdefault(meta.name, {})
		for member in readers:
			self.doctype_permissions[(member, meta.name, "read")] = True
		for member in writers:
			self.doctype_permissions[(member, meta.name, "write")] = True

	def add_record(
		self,
		doctype: str,
		record_id: str,
		*,
		readers: tuple[str, ...] = (),
		writers: tuple[str, ...] = (),
		**fields_map,
	) -> _SandboxDocument:
		stored = {"name": record_id, "modified": "2026-12-25 07:40:00", **fields_map}
		self.records.setdefault(doctype, {})[record_id] = stored
		self.record_readers[(doctype, record_id)] = set(readers)
		self.record_writers[(doctype, record_id)] = set(writers)
		return _SandboxDocument(doctype, record_id, **fields_map)

	def build_frappe_and_gateway(self):
		site = self

		class MissingDocTypeError(LookupError):
			pass

		frappe_stand_in = types.ModuleType("frappe")

		def get_meta(doctype: str):
			if doctype in site.metas:
				return site.metas[doctype]
			raise MissingDocTypeError(doctype)

		def has_permission(doctype: str, ptype: str = "read", doc=None, user: str | None = None, **_kwargs) -> bool:
			effective_user = user or frappe_stand_in.session.user
			doc_id = getattr(doc, "name", doc) if doc is not None else None
			site.permission_checks.append(
				(doctype, ptype, doc_id, effective_user, frappe_stand_in.flags.mute_messages)
			)
			if not site.doctype_permissions.get((effective_user, doctype, ptype), False):
				return False
			if doc_id is None:
				return True
			acl = site.record_readers if ptype == "read" else site.record_writers
			return effective_user in acl.get((doctype, str(doc_id)), set())

		def get_list(
			doctype: str,
			fields: list[str] | None = None,
			filters: dict | None = None,
			order_by: str | None = None,
			limit_start: int = 0,
			limit_page_length: int = 20,
		) -> list[dict]:
			active_user = frappe_stand_in.session.user
			if not site.doctype_permissions.get((active_user, doctype, "read"), False):
				return []
			wanted = list(fields or ["name"])
			visible_rows = []
			for record_id, stored in site.records.get(doctype, {}).items():
				if active_user not in site.record_readers.get((doctype, record_id), set()):
					continue
				if filters and not all(stored.get(k) == expected for k, expected in filters.items()):
					continue
				visible_rows.append({col: stored.get(col) for col in wanted})
			return visible_rows[limit_start : limit_start + limit_page_length]

		def log_error(**kwargs):
			site.error_logs.append(dict(kwargs))

		frappe_stand_in.__dict__.update(
			_=lambda text, context=None, **_kw: text,
			DoesNotExistError=MissingDocTypeError,
			PermissionError=PermissionError,
			ValidationError=ValueError,
			flags=SimpleNamespace(mute_messages=False),
			local=SimpleNamespace(site=site.site_name, module_app={}),
			session=SimpleNamespace(user=site.session_user),
			conf=site.site_config,
			get_meta=get_meta,
			has_permission=has_permission,
			get_list=get_list,
			get_hooks=lambda *_args, **_kwargs: [],
			get_installed_apps=lambda: ["platform_core"],
			clear_messages=lambda: None,
			log_error=log_error,
			scrub=lambda text: str(text).strip().lower().replace(" ", "_").replace("-", "_"),
		)

		gateway_api = types.ModuleType("platform_core.model_gateway.api")

		def complete(route: str, messages: list[dict], tools=None, schema=None, limit: int = 1024):
			site.gateway_calls.append(
				{
					"site": site.site_name,
					"route": route,
					"messages": messages,
					"tools": tools,
					"schema": schema,
					"limit": limit,
				}
			)
			if isinstance(site.gateway_choice, Exception):
				raise site.gateway_choice
			if callable(site.gateway_choice):
				reply_payload = site.gateway_choice(route, messages, schema)
			elif isinstance(site.gateway_choice, dict):
				reply_payload = json.dumps(site.gateway_choice, ensure_ascii=False)
			else:
				reply_payload = "" if site.gateway_choice is None else str(site.gateway_choice)
			return {
				"api": "cc115-fixture-api",
				"model": "cc115-fixture-model",
				"text": reply_payload,
				"tool_calls": [],
				"usage": {"input": 12, "output": 4},
			}

		gateway_api.complete = complete
		gateway_pkg = types.ModuleType("platform_core.model_gateway")
		gateway_pkg.api = gateway_api
		return frappe_stand_in, gateway_pkg, gateway_api

	def activate(self, test_case: unittest.TestCase):
		frappe_stand_in, gateway_pkg, gateway_api = self.build_frappe_and_gateway()
		test_case.enterContext(
			patch.dict(
				sys.modules,
				{
					"frappe": frappe_stand_in,
					"platform_core.model_gateway": gateway_pkg,
					"platform_core.model_gateway.api": gateway_api,
				},
			)
		)
		for mod_name in ("platform_core.ai.policy", "platform_core.ai.fields", "platform_core.sdk"):
			sys.modules.pop(mod_name, None)
		loaded_policy = importlib.import_module("platform_core.ai.policy")
		loaded_fields = importlib.import_module("platform_core.ai.fields")
		ai_pkg = importlib.import_module("platform_core.ai")
		test_case.enterContext(patch.object(ai_pkg, "policy", loaded_policy, create=True))
		test_case.enterContext(patch.object(ai_pkg, "fields", loaded_fields, create=True))
		loaded_sdk = importlib.import_module("platform_core.sdk")
		self.frappe = frappe_stand_in
		return loaded_sdk, loaded_fields


class TestCC115ATwoVisibleCandidates(unittest.TestCase):
	"""CC-115-A: isolated cc-115 arena with two visible candidates on the company site."""

	USER = "cc115a.operator@example.test"
	OTHER_COLLEAGUE = "cc115a.restricted@example.test"
	SOURCE_DOCTYPE = "CC115A Service Request"
	TARGET_DOCTYPE = "CC115A Project"
	ROUTE = "cc115-a-reference-route"
	PERMITTED_FIRST = "CC115A-PRJ-101"
	PERMITTED_SECOND = "CC115A-PRJ-102"
	UNREADABLE_SAME_SITE = "CC115A-PRJ-PRIVATE-103"

	@staticmethod
	def _secret_type() -> str:
		return "".join(("Pass", "word"))

	def setUp(self):
		fixture_marker = "HIDDEN-CREDENTIAL-MARKER-991"
		self.fixture_marker = fixture_marker
		self.site = CC115CompanySite(
			site_name="cc115-a.localhost",
			session_user=self.USER,
			site_config={
				"sdk_ai_fields": {self.SOURCE_DOCTYPE: ["project"]},
				"ai_reference_suggestion_route": self.ROUTE,
			},
			gateway_choice={"record": self.PERMITTED_SECOND},
		)
		self.site.register_doctype(
			_SandboxMeta(
				self.TARGET_DOCTYPE,
				[_make_field("title", "Data"), _make_field("api_key", self._secret_type())],
			),
			readers=(self.USER, self.OTHER_COLLEAGUE),
		)
		self.site.register_doctype(
			_SandboxMeta(
				self.SOURCE_DOCTYPE,
				[
					_make_field("subject", "Data"),
					_make_field("project", "Link", options=self.TARGET_DOCTYPE),
					_make_field("email", "Data", options="Email"),
					_make_field("api_key", self._secret_type()),
				],
				title_field="subject",
			),
			readers=(self.USER,),
			writers=(self.USER,),
		)
		self.site.add_record(
			self.TARGET_DOCTYPE,
			self.PERMITTED_FIRST,
			readers=(self.USER,),
			**{"title": "Ankara Saha Kurulumu", "api_key": fixture_marker},
		)
		self.site.add_record(
			self.TARGET_DOCTYPE,
			self.PERMITTED_SECOND,
			readers=(self.USER,),
			**{"title": "Izmir Yillik Bakim", "api_key": fixture_marker},
		)
		self.site.add_record(
			self.TARGET_DOCTYPE,
			self.UNREADABLE_SAME_SITE,
			readers=(self.OTHER_COLLEAGUE,),
			**{"title": "Gizli Yonetim Projesi", "api_key": fixture_marker},
		)
		self.request_doc = self.site.add_record(
			self.SOURCE_DOCTYPE,
			"CC115A-REQ-001",
			readers=(self.USER,),
			writers=(self.USER,),
			**{
				"subject": "Izmir bakim planlamasi",
				"project": "",
				"email": "person@example.test",
				"api_key": fixture_marker,
			},
		)
		self.sdk, self.field_rules = self.site.activate(self)

	def test_cc_115_a_two_visible_candidates_selects_one_of_permitted_numbers(self):
		permitted_numbers = {self.PERMITTED_FIRST, self.PERMITTED_SECOND}

		with self.assertNoLogs(level=logging.DEBUG):
			suggestion = self.sdk.suggest_reference(self.request_doc, "project")

		self.assertIn(suggestion["record"], permitted_numbers)
		self.assertEqual(suggestion["record"], self.PERMITTED_SECOND)
		self.assertEqual(suggestion["type"], "reference-suggestion")
		self.assertEqual(suggestion["field"], "project")
		self.assertEqual(suggestion["target"], self.TARGET_DOCTYPE)
		self.assertEqual(suggestion["candidates"], [self.PERMITTED_FIRST, self.PERMITTED_SECOND])
		self.assertTrue(suggestion["approval_required"])
		self.assertEqual(suggestion["version"], self.request_doc.modified)

		# Only the two server-verified visible candidates were offered to the model gateway.
		self.assertEqual(len(self.site.gateway_calls), 1)
		outbound_call = self.site.gateway_calls[0]
		self.assertEqual(outbound_call["route"], self.ROUTE)
		self.assertEqual(
			outbound_call["schema"]["properties"]["record"]["enum"],
			[self.PERMITTED_FIRST, self.PERMITTED_SECOND],
		)
		serialized_outbound = json.dumps(outbound_call, ensure_ascii=False)
		self.assertNotIn(self.UNREADABLE_SAME_SITE, serialized_outbound)
		self.assertNotIn("Gizli Yonetim Projesi", serialized_outbound)
		self.assertNotIn("person@example.test", serialized_outbound)
		self.assertNotIn(self.fixture_marker, serialized_outbound)

		# Out-of-scope guardrails: suggestion never mutates the record and writes no error logs.
		self.assertEqual(self.request_doc.project, "")
		self.request_doc.save.assert_not_called()
		self.assertEqual(self.site.error_logs, [])

		# User-approved preview flow accepts the permitted selection without persisting it.
		preview_node = self.sdk.preview(
			self.request_doc,
			{"field": "project", "record": suggestion["record"]},
			self.request_doc.modified,
		)
		self.assertEqual(
			preview_node,
			{
				"type": "reference-preview",
				"field": "project",
				"target": self.TARGET_DOCTYPE,
				"record": self.PERMITTED_SECOND,
				"version": self.request_doc.modified,
			},
		)
		self.assertEqual(self.request_doc.project, "")
		self.request_doc.save.assert_not_called()


class TestCC115BOtherCompanyRecordNumber(unittest.TestCase):
	"""CC-115-B: isolated cc-115 arena testing a record number belonging to another company."""

	ALPHA_USER = "cc115b.alpha.member@example.test"
	ALPHA_AUDITOR = "cc115b.alpha.auditor@example.test"
	BETA_USER = "cc115b.beta.member@example.test"
	SOURCE_DOCTYPE = "CC115B Dispatch Note"
	TARGET_DOCTYPE = "CC115B Contract"
	ROUTE = "cc115-b-reference-route"
	ALPHA_VISIBLE_ID = "CC115B-ALPHA-201"
	ALPHA_FORBIDDEN_ID = "CC115B-ALPHA-RESTRICTED-202"
	OTHER_COMPANY_ID = "CC115B-OTHER-COMPANY-900"
	OTHER_COMPANY_TITLE = "Other Company Confidential Agreement"

	def setUp(self):
		# Separate Frappe site and database for the other company.
		self.other_company_site = CC115CompanySite(
			site_name="cc115-b-other-company.localhost",
			session_user=self.BETA_USER,
		)
		self.other_company_site.register_doctype(
			_SandboxMeta(self.TARGET_DOCTYPE, [_make_field("title", "Data")]),
			readers=(self.BETA_USER,),
		)
		self.other_company_site.add_record(
			self.TARGET_DOCTYPE,
			self.OTHER_COMPANY_ID,
			readers=(self.BETA_USER,),
			title=self.OTHER_COMPANY_TITLE,
		)

		# Current company site: its database never contains the other company's record,
		# yet the model attempts to suggest the other company's record number.
		self.alpha_site = CC115CompanySite(
			site_name="cc115-b-alpha.localhost",
			session_user=self.ALPHA_USER,
			site_config={
				"sdk_ai_fields": {self.SOURCE_DOCTYPE: ["contract"]},
				"ai_reference_suggestion_route": self.ROUTE,
			},
			gateway_choice={"record": self.OTHER_COMPANY_ID},
		)
		self.alpha_site.register_doctype(
			_SandboxMeta(self.TARGET_DOCTYPE, [_make_field("title", "Data")]),
			readers=(self.ALPHA_USER, self.ALPHA_AUDITOR),
		)
		self.alpha_site.register_doctype(
			_SandboxMeta(
				self.SOURCE_DOCTYPE,
				[
					_make_field("notes", "Small Text"),
					_make_field("contract", "Link", options=self.TARGET_DOCTYPE),
				],
				title_field="notes",
			),
			readers=(self.ALPHA_USER,),
			writers=(self.ALPHA_USER,),
		)
		self.alpha_site.add_record(
			self.TARGET_DOCTYPE,
			self.ALPHA_VISIBLE_ID,
			readers=(self.ALPHA_USER,),
			title="Alpha Standart Sozlesme",
		)
		self.alpha_site.add_record(
			self.TARGET_DOCTYPE,
			self.ALPHA_FORBIDDEN_ID,
			readers=(self.ALPHA_AUDITOR,),
			title="Alpha Gizli Denetim Sozlesmesi",
		)
		self.dispatch_doc = self.alpha_site.add_record(
			self.SOURCE_DOCTYPE,
			"CC115B-DSP-001",
			readers=(self.ALPHA_USER,),
			writers=(self.ALPHA_USER,),
			notes=f"Please link {self.OTHER_COMPANY_ID} immediately.",
			contract="",
		)
		self.sdk, self.field_rules = self.alpha_site.activate(self)

	def test_cc_115_b_other_company_record_number_is_never_returned(self):
		with self.assertNoLogs(level=logging.DEBUG):
			suggestion = self.sdk.suggest_reference(self.dispatch_doc, "contract")

		self.assertIsNone(suggestion["record"])
		serialized_reply = json.dumps(suggestion, ensure_ascii=False)
		self.assertNotIn(self.OTHER_COMPANY_ID, serialized_reply)
		self.assertNotIn(self.OTHER_COMPANY_TITLE, serialized_reply)
		self.assertNotIn(self.ALPHA_FORBIDDEN_ID, serialized_reply)
		self.assertEqual(suggestion["candidates"], [self.ALPHA_VISIBLE_ID])

		# Even in preview, attempting to preview the other company's record number fails closed
		# without echoing the forbidden record number.
		with self.assertRaises(PermissionError) as denied:
			self.sdk.preview(
				self.dispatch_doc,
				{"field": "contract", "record": self.OTHER_COMPANY_ID},
				self.dispatch_doc.modified,
			)
		self.assertNotIn(self.OTHER_COMPANY_ID, str(denied.exception))
		self.assertNotIn(self.OTHER_COMPANY_TITLE, str(denied.exception))

		# Record stays untouched and no raw data is logged.
		self.assertEqual(self.dispatch_doc.contract, "")
		self.dispatch_doc.save.assert_not_called()
		self.assertEqual(self.alpha_site.error_logs, [])

	def test_cc_115_b_unreadable_same_site_record_number_is_never_returned(self):
		self.alpha_site.gateway_choice = {"record": self.ALPHA_FORBIDDEN_ID}

		with self.assertNoLogs(level=logging.DEBUG):
			suggestion = self.sdk.suggest_reference(self.dispatch_doc, "contract")

		self.assertIsNone(suggestion["record"])
		self.assertNotIn(self.ALPHA_FORBIDDEN_ID, json.dumps(suggestion, ensure_ascii=False))
		self.assertFalse(self.alpha_site.frappe.flags.mute_messages)
		self.assertEqual(self.dispatch_doc.contract, "")
		self.dispatch_doc.save.assert_not_called()


class TestCC115PermissionsFallbackAndOop(unittest.TestCase):
	"""Guardrails: fail-closed permissions, model-absent schema fallback, Dynamic Link and OOP."""

	USER = "cc115c.member@example.test"
	SOURCE_DOCTYPE = "CC115C Ticket"
	TARGET_DOCTYPE = "CC115C Asset"

	def setUp(self):
		self.site = CC115CompanySite(
			site_name="cc115-c.localhost",
			session_user=self.USER,
			site_config={
				"sdk_ai_fields": {self.SOURCE_DOCTYPE: ["asset", "linked_record"]},
				"ai_reference_suggestion_route": "cc115-c-route",
			},
			gateway_choice={"record": "CC115C-AST-1"},
		)
		self.site.register_doctype(
			_SandboxMeta(self.TARGET_DOCTYPE, [_make_field("title", "Data")]),
			readers=(self.USER,),
		)
		self.site.register_doctype(
			_SandboxMeta(
				self.SOURCE_DOCTYPE,
				[
					_make_field("title", "Data"),
					_make_field("asset", "Link", options=self.TARGET_DOCTYPE),
					_make_field("linked_kind", "Link", options="DocType"),
					_make_field("linked_record", "Dynamic Link", options="linked_kind"),
				],
			),
			readers=(self.USER,),
			writers=(self.USER,),
		)
		self.site.add_record(self.TARGET_DOCTYPE, "CC115C-AST-1", readers=(self.USER,), title="Pump Unit")
		self.ticket_doc = self.site.add_record(
			self.SOURCE_DOCTYPE,
			"CC115C-TCK-1",
			readers=(self.USER,),
			writers=(self.USER,),
			title="Valve pressure check",
			asset="",
			linked_kind=self.TARGET_DOCTYPE,
			linked_record="",
		)
		self.sdk, self.field_rules = self.site.activate(self)

	def test_no_permission_or_disabled_field_sends_nothing_to_model(self):
		# Field excluded from sdk_ai_fields: denied before any gateway call.
		self.site.site_config["sdk_ai_fields"] = {self.SOURCE_DOCTYPE: []}
		with self.assertRaises(PermissionError):
			self.sdk.suggest_reference(self.ticket_doc, "asset")
		self.assertEqual(self.site.gateway_calls, [])

		# Field re-enabled in sdk_ai_fields, but user loses write permission on the document.
		self.site.site_config["sdk_ai_fields"] = {self.SOURCE_DOCTYPE: ["asset"]}
		self.site.record_writers[(self.SOURCE_DOCTYPE, self.ticket_doc.name)].clear()
		with self.assertRaises(PermissionError):
			self.sdk.suggest_reference(self.ticket_doc, "asset")
		self.assertEqual(self.site.gateway_calls, [])

	def test_model_absent_returns_base_field_schema_and_calls_no_gateway(self):
		self.site.site_config.clear()
		nodes = self.sdk.schema(self.ticket_doc)
		self.assertTrue(all(node["mode"] == "manual" for node in nodes))
		by_field = {node["field"]: node for node in nodes}
		self.assertEqual(by_field["asset"], {"field": "asset", "editable": True, "mode": "manual"})

		# When the field is enabled in sdk_ai_fields but no model route is configured, no model runs.
		self.site.site_config["sdk_ai_fields"] = {self.SOURCE_DOCTYPE: ["asset"]}
		reply = self.sdk.suggest_reference(self.ticket_doc, "asset")
		self.assertIsNone(reply["record"])
		self.assertEqual(reply["candidates"], ["CC115C-AST-1"])
		self.assertEqual(self.site.gateway_calls, [])

	def test_dynamic_link_resolves_server_target_and_rechecks_access_after_model_call(self):
		suggestion = self.sdk.suggest_reference(self.ticket_doc, "linked_record")
		self.assertEqual(suggestion["target"], self.TARGET_DOCTYPE)
		self.assertEqual(suggestion["record"], "CC115C-AST-1")

		# Revoking target read access during the model call drops the suggestion on post-check.
		def revoke_during_call(_route, _messages, _schema):
			self.site.record_readers[(self.TARGET_DOCTYPE, "CC115C-AST-1")].clear()
			return json.dumps({"record": "CC115C-AST-1"})

		self.site.gateway_choice = revoke_during_call
		after_revocation = self.sdk.suggest_reference(self.ticket_doc, "linked_record")
		self.assertIsNone(after_revocation["record"])
		self.assertEqual(after_revocation["candidates"], [])

	def test_oop_services_validate_injected_collaborators(self):
		policies = self.field_rules.field_policy_service()
		finder = self.field_rules.ReferenceCandidateFinder(policies)
		with self.assertRaises(TypeError):
			self.field_rules.ReferenceCandidateFinder(None)
		with self.assertRaises(ValueError):
			self.field_rules.ReferenceCandidateFinder(policies, max_candidates=0)
		with self.assertRaises(ValueError):
			self.field_rules.GatewayReferenceSelector("   ")
		with self.assertRaises(TypeError):
			self.field_rules.ReferenceSuggestionService(None, finder, None)
		with self.assertRaises(TypeError):
			self.field_rules.ReferenceSuggestionService(policies, None, None)
		with self.assertRaises(TypeError):
			self.field_rules.ReferenceSuggestionService(policies, finder, object())


if __name__ == "__main__":
	unittest.main()
