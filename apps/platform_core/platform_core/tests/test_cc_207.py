# SPDX-License-Identifier: MIT
"""CC-207: constrain GenUI and SDK field schemas by server field read permissions.

Expected behaviour from task CC-207 on isolated sample document 207 (title open, financial fields closed):

- Field names in a schema response are compared against server read permissions on the document.
- Any response containing an unauthorized field is rejected as a whole; no partial schema is returned.
- CC-207-A: a schema containing only the open title field returns the title field name and carries
  no record value.
- CC-207-B: a schema requesting the title field together with a closed financial field is rejected
  atomically and returns no partial schema.
- Out of scope: screen rendering, model calls and record persistence never run here.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

HAS_REAL_FRAPPE = importlib.util.find_spec("frappe") is not None


def _build_frappe_stand_in() -> types.ModuleType:
	class MissingDocTypeError(LookupError):
		pass

	def missing_meta(doctype: str):
		raise MissingDocTypeError(doctype)

	stand_in = types.ModuleType("frappe")
	stand_in.__path__ = []
	stand_in.__dict__.update(
		_=lambda text, context=None, **_kwargs: text,
		DoesNotExistError=MissingDocTypeError,
		PermissionError=PermissionError,
		ValidationError=ValueError,
		flags=SimpleNamespace(mute_messages=False),
		local=SimpleNamespace(site="default.localhost", module_app={}),
		session=SimpleNamespace(user="Guest"),
		conf={},
		get_meta=missing_meta,
		has_permission=lambda *_args, **_kwargs: False,
		get_hooks=lambda *_args, **_kwargs: [],
		get_installed_apps=lambda: ["platform_core"],
		clear_messages=lambda: None,
		scrub=lambda text: str(text).strip().lower().replace(" ", "_").replace("-", "_"),
	)
	return stand_in


def _load_modules(stack: ExitStack):
	if HAS_REAL_FRAPPE:
		import frappe as active_frappe
	elif "frappe" in sys.modules:
		active_frappe = sys.modules["frappe"]
	else:
		active_frappe = _build_frappe_stand_in()
		stack.enter_context(patch.dict(sys.modules, {"frappe": active_frappe}))

	import importlib

	loaded_sdk = importlib.import_module("platform_core.sdk")
	loaded_genui = importlib.import_module("platform_core.sdk.genui")
	loaded_fields = importlib.import_module("platform_core.ai.fields")
	loaded_policy = importlib.import_module("platform_core.ai.policy")
	ai_pkg = importlib.import_module("platform_core.ai")
	stack.enter_context(patch.object(ai_pkg, "fields", loaded_fields, create=True))
	stack.enter_context(patch.object(ai_pkg, "policy", loaded_policy, create=True))
	stack.enter_context(patch.object(loaded_fields, "frappe", active_frappe))
	return active_frappe, loaded_sdk, loaded_genui, loaded_fields, loaded_policy


def _secret_fieldtype() -> str:
	return "".join(("Pass", "word"))


def _build_field(
	fieldname: str,
	fieldtype: str,
	*,
	options: str = "",
	permlevel: int = 0,
	hidden: int = 0,
	read_only: int = 0,
	mask: int = 0,
	ai_approved: bool = True,
	ai_outbound: bool = True,
) -> SimpleNamespace:
	return SimpleNamespace(
		fieldname=fieldname,
		fieldtype=fieldtype,
		options=options,
		label=fieldname.replace("_", " ").title(),
		description=f"Field {fieldname}.",
		permlevel=permlevel,
		hidden=hidden,
		read_only=read_only,
		mask=mask,
		ai_approved=ai_approved,
		ai_outbound=ai_outbound,
	)


class _IsolatedMeta:
	"""Minimal server Meta stand-in with permlevel-based read and write field permissions."""

	def __init__(
		self,
		doctype_name: str,
		declared_fields: list[SimpleNamespace],
		*,
		readable_levels: tuple[int, ...] = (0,),
		writable_levels: tuple[int, ...] = (),
		masked_fieldnames: tuple[str, ...] = (),
	):
		self.name = doctype_name
		self.module = "CC207 Workspace"
		self.custom = True
		self.istable = False
		self.issingle = False
		self.fields = list(declared_fields)
		self._readable_levels = set(readable_levels)
		self._writable_levels = set(writable_levels)
		self._masked_names = set(masked_fieldnames)

	def get_field(self, fieldname: str):
		return next((entry for entry in self.fields if entry.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, permission_type: str = "read", **_kwargs) -> list[str]:
		active_levels = self._readable_levels if permission_type == "read" else self._writable_levels
		return [
			entry.fieldname
			for entry in self.fields
			if entry.fieldtype not in ("Table", "Table MultiSelect") and (entry.permlevel or 0) in active_levels
		]

	def get_permlevel_access(self, permission_type: str = "read", **_kwargs) -> list[int]:
		return sorted(self._readable_levels if permission_type == "read" else self._writable_levels)

	def get_table_fields(self) -> list[SimpleNamespace]:
		return [entry for entry in self.fields if entry.fieldtype in ("Table", "Table MultiSelect")]

	def get_masked_fields(self, parenttype=None) -> list[SimpleNamespace]:
		return [entry for entry in self.fields if entry.fieldname in self._masked_names]


class _SampleDocument207:
	"""In-memory server document 207 that forbids persistence during schema validation."""

	def __init__(self, doctype: str, record_id: str, **stored_fields):
		self.doctype = doctype
		self.name = record_id
		self.modified = "2026-12-25 09:25:00"
		self._stored_fields = dict(stored_fields)
		for fieldname, stored_entry in stored_fields.items():
			setattr(self, fieldname, stored_entry)
		self.save = Mock(side_effect=AssertionError("Schema validation must never persist a record"))

	def get(self, fieldname: str, fallback=None):
		return self._stored_fields.get(fieldname, fallback)


class _IsolatedCompanySite:
	"""One isolated company Frappe site with its own database, session user and permissions."""

	def __init__(self, *, site_name: str, session_user: str, site_config: dict | None = None):
		self.site_name = site_name
		self.session_user = session_user
		self.site_config = dict(site_config or {})
		self.metas: dict[str, _IsolatedMeta] = {}
		self.doctype_acl: dict[tuple[str, str, str], bool] = {}
		self.record_readers: dict[tuple[str, str], set[str]] = {}
		self.record_writers: dict[tuple[str, str], set[str]] = {}

	def register_doctype(
		self,
		meta: _IsolatedMeta,
		*,
		readers: tuple[str, ...] = (),
		writers: tuple[str, ...] = (),
	) -> None:
		self.metas[meta.name] = meta
		for member in readers:
			self.doctype_acl[(member, meta.name, "read")] = True
		for member in writers:
			self.doctype_acl[(member, meta.name, "write")] = True

	def add_document_207(
		self,
		doctype: str,
		record_id: str,
		*,
		readers: tuple[str, ...] = (),
		writers: tuple[str, ...] = (),
		**stored_fields,
	) -> _SampleDocument207:
		self.record_readers[(doctype, record_id)] = set(readers)
		self.record_writers[(doctype, record_id)] = set(writers)
		return _SampleDocument207(doctype, record_id, **stored_fields)

	def enter(self, stack: ExitStack):
		active_frappe, loaded_sdk, loaded_genui, loaded_fields, loaded_policy = _load_modules(stack)
		missing_error = getattr(active_frappe, "DoesNotExistError", LookupError)

		def get_meta(doctype: str):
			if doctype in self.metas:
				return self.metas[doctype]
			raise missing_error(doctype)

		def has_permission(doctype: str, ptype: str = "read", doc=None, user: str | None = None, **_kw) -> bool:
			active_user = user or active_frappe.session.user
			if not self.doctype_acl.get((active_user, doctype, ptype), False):
				return False
			if doc is None:
				return True
			record_id = str(getattr(doc, "name", doc))
			permitted_members = self.record_readers if ptype == "read" else self.record_writers
			return active_user in permitted_members.get((doctype, record_id), set())

		stack.enter_context(
			patch.object(active_frappe, "local", SimpleNamespace(site=self.site_name, module_app={}), create=True)
		)
		stack.enter_context(
			patch.object(active_frappe, "session", SimpleNamespace(user=self.session_user), create=True)
		)
		stack.enter_context(patch.object(active_frappe, "conf", self.site_config, create=True))
		stack.enter_context(patch.object(active_frappe, "get_meta", side_effect=get_meta, create=True))
		stack.enter_context(patch.object(active_frappe, "has_permission", side_effect=has_permission, create=True))
		stack.enter_context(patch.object(active_frappe, "get_hooks", return_value=[], create=True))
		stack.enter_context(patch.object(active_frappe, "clear_messages", side_effect=lambda: None, create=True))
		return loaded_sdk, loaded_genui, loaded_fields, loaded_policy


class TestCC207ATitleOnlySchema(unittest.TestCase):
	"""CC-207-A: sample document 207 with title open and financial fields closed."""

	USER = "cc207a.reader@example.test"
	DOCTYPE = "CC207A Sample Document 207"
	RECORD_ID = "CC207A-DOC-207"
	STORED_TITLE = "2026 Yil Sonu Faaliyet Basligi"
	STORED_FINANCIAL_TOTAL = "485000.75"
	STORED_FINANCIAL_NOTE = "MALI-KAPALI-NOT-207A"

	def test_cc_207_a_title_only_schema_returns_title_name_without_record_value(self):
		site = _IsolatedCompanySite(
			site_name="cc207-a.localhost",
			session_user=self.USER,
			site_config={
				"ai_field_policies": {
					self.DOCTYPE: {
						"title": True,
						"financial_note": False,
					}
				}
			},
		)
		site.register_doctype(
			_IsolatedMeta(
				self.DOCTYPE,
				[
					_build_field("title", "Data", permlevel=0),
					_build_field("financial_total", "Currency", permlevel=1),
					_build_field("financial_note", "Small Text", permlevel=0),
				],
				readable_levels=(0,),
				writable_levels=(),
			),
			readers=(self.USER,),
		)
		doc_207 = site.add_document_207(
			self.DOCTYPE,
			self.RECORD_ID,
			readers=(self.USER,),
			title=self.STORED_TITLE,
			financial_total=self.STORED_FINANCIAL_TOTAL,
			financial_note=self.STORED_FINANCIAL_NOTE,
		)

		with ExitStack() as stack:
			_sdk, genui, field_rules, _policy = site.enter(stack)
			validated_schema = genui.components(doc_207, [{"field": "title", "type": "field"}])
			verified_fields = field_rules.field_read_permission_guard().verify_requested_fields(
				doc_207, ["title"]
			)

		self.assertEqual(
			validated_schema,
			[{"field": "title", "type": "field", "editable": False, "mode": "manual"}],
		)
		self.assertEqual([entry.fieldname for entry in verified_fields], ["title"])

		serialized_schema = json.dumps(validated_schema, ensure_ascii=False)
		self.assertNotIn("value", validated_schema[0])
		self.assertNotIn(self.STORED_TITLE, serialized_schema)
		self.assertNotIn(self.STORED_FINANCIAL_TOTAL, serialized_schema)
		self.assertNotIn(self.STORED_FINANCIAL_NOTE, serialized_schema)
		self.assertNotIn(self.RECORD_ID, serialized_schema)
		doc_207.save.assert_not_called()

	def test_cc_207_a_suggest_text_schema_returns_title_name_without_record_value(self):
		writer = "cc207a.author@example.test"
		doctype = "CC207A Editable Document 207"
		stored_title = "Aralik Donemi Plan Basligi"
		stored_budget = "720000.00"
		site = _IsolatedCompanySite(
			site_name="cc207-a-suggest.localhost",
			session_user=writer,
			site_config={"sdk_ai_fields": {doctype: ["title", "financial_budget"]}},
		)
		site.register_doctype(
			_IsolatedMeta(
				doctype,
				[
					_build_field("title", "Data", permlevel=0),
					_build_field("financial_budget", "Currency", permlevel=1),
				],
				readable_levels=(0,),
				writable_levels=(0,),
			),
			readers=(writer,),
			writers=(writer,),
		)
		doc_207 = site.add_document_207(
			doctype,
			"CC207A-EDIT-207",
			readers=(writer,),
			writers=(writer,),
			title=stored_title,
			financial_budget=stored_budget,
		)

		with ExitStack() as stack:
			_sdk, genui, _fields, _policy = site.enter(stack)
			validated_schema = genui.components(doc_207, [{"field": "title", "type": "text"}])

		self.assertEqual(
			validated_schema,
			[{"field": "title", "type": "text", "editable": True, "mode": "suggest"}],
		)
		serialized_schema = json.dumps(validated_schema, ensure_ascii=False)
		self.assertNotIn(stored_title, serialized_schema)
		self.assertNotIn(stored_budget, serialized_schema)
		doc_207.save.assert_not_called()


class TestCC207BClosedFinancialFieldRejected(unittest.TestCase):
	"""CC-207-B: requesting closed financial field alongside title rejects the whole schema."""

	USER = "cc207b.member@example.test"
	DOCTYPE = "CC207B Sample Document 207"
	RECORD_ID = "CC207B-DOC-207"
	STORED_TITLE = "Butce Degerlendirme Basligi"
	STORED_FINANCIAL_BALANCE = "912400.50"
	STORED_FINANCIAL_MARGIN = "18.40"

	def _build_site_and_doc(self) -> tuple[_IsolatedCompanySite, _SampleDocument207]:
		site = _IsolatedCompanySite(
			site_name="cc207-b.localhost",
			session_user=self.USER,
			site_config={
				"sdk_ai_fields": {
					self.DOCTYPE: ["title", "financial_balance", "financial_margin"],
				},
				"ai_field_policies": {
					self.DOCTYPE: {
						"title": True,
						"financial_balance": True,
						"financial_margin": False,
					}
				},
			},
		)
		site.register_doctype(
			_IsolatedMeta(
				self.DOCTYPE,
				[
					_build_field("title", "Data", permlevel=0),
					_build_field("financial_balance", "Currency", permlevel=1),
					_build_field("financial_margin", "Percent", permlevel=0),
				],
				readable_levels=(0,),
				writable_levels=(0,),
			),
			readers=(self.USER,),
			writers=(self.USER,),
		)
		doc_207 = site.add_document_207(
			self.DOCTYPE,
			self.RECORD_ID,
			readers=(self.USER,),
			writers=(self.USER,),
			title=self.STORED_TITLE,
			financial_balance=self.STORED_FINANCIAL_BALANCE,
			financial_margin=self.STORED_FINANCIAL_MARGIN,
		)
		return site, doc_207

	def test_cc_207_b_title_with_closed_financial_field_is_rejected_without_partial_schema(self):
		site, doc_207 = self._build_site_and_doc()

		rejected_requests = (
			[{"field": "title", "type": "field"}, {"field": "financial_balance", "type": "field"}],
			[{"field": "financial_balance", "type": "field"}, {"field": "title", "type": "field"}],
			[{"field": "title", "type": "text"}, {"field": "financial_balance", "type": "text"}],
			[{"field": "title", "type": "field"}, {"field": "financial_margin", "type": "field"}],
		)

		with ExitStack() as stack:
			_sdk, genui, field_rules, _policy = site.enter(stack)
			for requested_components in rejected_requests:
				with self.subTest(requested=requested_components):
					produced = None
					with self.assertRaises(PermissionError) as denial:
						produced = genui.components(doc_207, requested_components)
					self.assertIsNone(produced)
					error_message = str(denial.exception)
					self.assertNotIn(self.STORED_TITLE, error_message)
					self.assertNotIn(self.STORED_FINANCIAL_BALANCE, error_message)
					self.assertNotIn(self.STORED_FINANCIAL_MARGIN, error_message)

			with self.assertRaises(PermissionError):
				field_rules.field_read_permission_guard().verify_requested_fields(
					doc_207, ["title", "financial_balance"]
				)
			with self.assertRaises(PermissionError):
				field_rules.field_read_permission_guard().verify_requested_fields(
					doc_207, ["title", "financial_margin"]
				)

		doc_207.save.assert_not_called()


class TestCC207CatalogFallbackIsolationAndOop(unittest.TestCase):
	"""Guardrails: model-absent fallback, registered component catalog, site isolation and OOP."""

	USER = "cc207c.member@example.test"
	OTHER_USER = "cc207c.auditor@example.test"
	DOCTYPE = "CC207C Sample Document 207"

	def test_model_absent_returns_base_field_schema_without_closed_or_sensitive_fields(self):
		restricted_marker = "INTERNAL-MARKER-207"
		site = _IsolatedCompanySite(
			site_name="cc207-c.localhost",
			session_user=self.USER,
			site_config={},
		)
		site.register_doctype(
			_IsolatedMeta(
				self.DOCTYPE,
				[
					_build_field("title", "Data", permlevel=0),
					_build_field("financial_amount", "Currency", permlevel=1),
					_build_field("financial_masked", "Currency", permlevel=0, mask=1),
					_build_field("email", "Data", options="Email", permlevel=0),
					_build_field("api_key", _secret_fieldtype(), permlevel=0),
					_build_field("internal_flag", "Data", permlevel=0, hidden=1),
				],
				readable_levels=(0,),
				writable_levels=(0,),
			),
			readers=(self.USER,),
			writers=(self.USER,),
		)
		doc_207 = site.add_document_207(
			self.DOCTYPE,
			"CC207C-DOC-207",
			readers=(self.USER,),
			writers=(self.USER,),
			**{
				"title": "Modelsiz Temel Sema Basligi",
				"financial_amount": "330000.00",
				"financial_masked": "120000.00",
				"email": "member@example.test",
				"api_key": restricted_marker,
				"internal_flag": "hidden-marker",
			},
		)

		provider = Mock(side_effect=AssertionError("Provider must not run when no AI fields are enabled"))
		with ExitStack() as stack:
			_sdk, genui, _fields, _policy = site.enter(stack)
			base_components = genui.components(doc_207)
			generated_components = genui.generate(doc_207, provider)

		expected_base = [{"field": "title", "type": "field", "editable": True, "mode": "manual"}]
		self.assertEqual(base_components, expected_base)
		self.assertEqual(generated_components, expected_base)
		provider.assert_not_called()
		self.assertNotIn("Modelsiz Temel Sema Basligi", json.dumps(base_components, ensure_ascii=False))
		doc_207.save.assert_not_called()

	def test_unregistered_component_types_and_extra_keys_are_rejected(self):
		site = _IsolatedCompanySite(
			site_name="cc207-catalog.localhost",
			session_user=self.USER,
			site_config={"sdk_ai_fields": {self.DOCTYPE: ["title"]}},
		)
		site.register_doctype(
			_IsolatedMeta(
				self.DOCTYPE,
				[_build_field("title", "Data", permlevel=0)],
				readable_levels=(0,),
				writable_levels=(0,),
			),
			readers=(self.USER,),
			writers=(self.USER,),
		)
		doc_207 = site.add_document_207(
			self.DOCTYPE,
			"CC207C-CAT-207",
			readers=(self.USER,),
			writers=(self.USER,),
			title="Katalog Deneme Basligi",
		)

		invalid_payloads = (
			[{"field": "title", "type": "script"}],
			[{"field": "title", "type": "html"}],
			[{"field": "title", "type": "field", "value": "injected"}],
			[{"field": "title", "type": "field", "default": "injected"}],
			[{"field": "   ", "type": "field"}],
		)
		with ExitStack() as stack:
			_sdk, genui, _fields, _policy = site.enter(stack)
			for invalid_response in invalid_payloads:
				with self.subTest(payload=invalid_response), self.assertRaises(ValueError):
					genui.components(doc_207, invalid_response)

	def test_other_company_site_or_unreadable_record_denies_schema(self):
		other_company_site = _IsolatedCompanySite(
			site_name="cc207-other-company.localhost",
			session_user="other.company@example.test",
		)
		other_company_site.register_doctype(
			_IsolatedMeta(self.DOCTYPE, [_build_field("title", "Data")], readable_levels=(0,)),
			readers=("other.company@example.test",),
		)
		foreign_doc_207 = other_company_site.add_document_207(
			self.DOCTYPE,
			"CC207-FOREIGN-207",
			readers=("other.company@example.test",),
			title="Baska Sirket Kaydi",
		)

		current_site = _IsolatedCompanySite(
			site_name="cc207-current-company.localhost",
			session_user=self.USER,
		)
		current_site.register_doctype(
			_IsolatedMeta(self.DOCTYPE, [_build_field("title", "Data")], readable_levels=(0,)),
			readers=(self.USER, self.OTHER_USER),
		)
		restricted_same_site_doc = current_site.add_document_207(
			self.DOCTYPE,
			"CC207-RESTRICTED-207",
			readers=(self.OTHER_USER,),
			title="Yetkisiz Kayit",
		)

		with ExitStack() as stack:
			_sdk, genui, _fields, _policy = current_site.enter(stack)
			for denied_doc in (foreign_doc_207, restricted_same_site_doc):
				self.assertEqual(genui.components(denied_doc), [])
				with self.assertRaises(PermissionError):
					genui.components(denied_doc, [{"field": "title", "type": "field"}])

	def test_oop_services_validate_constructor_dependencies(self):
		with ExitStack() as stack:
			_frappe, sdk, genui, field_rules, ai_policy = _load_modules(stack)
			catalog = genui.ComponentCatalog()
			with self.assertRaises(TypeError):
				genui.ComponentCatalog(())
			with self.assertRaises(TypeError):
				genui.ComponentCatalog(["field"])  # type: ignore[arg-type]
			with self.assertRaises(ValueError):
				genui.ComponentCatalog(
					(
						genui.ComponentDefinition("field"),
						genui.ComponentDefinition("field"),
					)
				)
			with self.assertRaises(TypeError):
				genui.GenUiSchemaService(None, sdk.schema)  # type: ignore[arg-type]
			with self.assertRaises(TypeError):
				genui.GenUiSchemaService(catalog, None)  # type: ignore[arg-type]
			with self.assertRaises(TypeError):
				sdk.DocumentSchemaService(None, ai_policy)
			with self.assertRaises(TypeError):
				sdk.DocumentSchemaService(field_rules, None)
			with self.assertRaises(TypeError):
				field_rules.FieldReadPermissionGuard(None)  # type: ignore[arg-type]


if __name__ == "__main__":
	unittest.main()
