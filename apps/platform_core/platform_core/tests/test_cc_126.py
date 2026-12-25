# SPDX-License-Identifier: MIT
"""CC-126: separate low-confidence field extractions for manual review.

Expected behaviour from task CC-126:

- Read a minimum confidence threshold for each field.
- Separate extractions below the field threshold into manual review.
- CC-126-A ("ninety percent confidence and eighty threshold"): the extracted candidate is
  suggested ready for user review (`status="ready_for_review"`, `suggested` populated,
  `separated_for_review=False`).
- CC-126-B ("missing confidence score"): no definite or confident result label is shown
  (`confidence=None`, `label="unverified"`, `status="needs_review"`, `suggested=None`,
  `separated_for_review=True`).
- Out-of-scope guardrails: raw document text and extracted candidates are never written to logs,
  and a model suggestion never mutates or saves a record directly.

Each test case constructs its own isolated cc-126 company site and calls the SDK product entry
points `platform_core.sdk.extract_field`, `platform_core.sdk.preview` and
`platform_core.sdk.schema`, as well as `platform_core.ai.fields.extract_field`.
"""

from __future__ import annotations

import importlib
import json
import logging
import sys
import types
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

DEFINITE_LABELS = frozenset(
	{
		"definite",
		"certain",
		"confident",
		"verified",
		"confirmed",
		"high_confidence",
		"ready_for_review",
		"kesin",
	}
)


def _make_field(
	fieldname: str,
	fieldtype: str,
	*,
	options: str = "",
	label: str | None = None,
	hidden: int = 0,
	read_only: int = 0,
	permlevel: int = 0,
	precision: str | None = None,
	ai_min_confidence: int | float | str | None = None,
):
	created = SimpleNamespace(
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
	if precision is not None:
		created.precision = precision
	if ai_min_confidence is not None:
		created.ai_min_confidence = ai_min_confidence
	return created


class _SandboxMeta:
	"""Minimal Frappe Meta stand-in for one isolated cc-126 DocType."""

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
		self.module = "CC126 Arena"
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
	"""In-memory record on one cc-126 company site."""

	def __init__(self, doctype: str, name: str, *, modified: str = "2026-12-25 10:55:00", **attributes):
		self.doctype = doctype
		self.name = name
		self.modified = modified
		self._attributes = dict(attributes)
		for key, entry in attributes.items():
			setattr(self, key, entry)
		self.save = Mock(side_effect=AssertionError("Model suggestion must never save a record"))

	def get(self, key: str, default=None):
		return getattr(self, key, self._attributes.get(key, default))


class CC126CompanySite:
	"""One isolated company site with its own database, permissions, thresholds and gateway."""

	def __init__(
		self,
		*,
		site_name: str,
		session_user: str,
		site_config: dict | None = None,
		gateway_reply: str | dict | Exception | None = None,
		gateway_tool_calls: list[dict] | None = None,
	):
		self.site_name = site_name
		self.session_user = session_user
		self.site_config = dict(site_config or {})
		self.gateway_reply = gateway_reply
		self.gateway_tool_calls = list(gateway_tool_calls or [])
		self.metas: dict[str, _SandboxMeta] = {}
		self.records: dict[str, dict[str, dict]] = {}
		self.doctype_permissions: dict[tuple[str, str, str], bool] = {}
		self.record_readers: dict[tuple[str, str], set[str]] = {}
		self.record_writers: dict[tuple[str, str], set[str]] = {}
		self.gateway_calls: list[dict] = []
		self.error_logs: list[dict] = []

	def register_doctype(
		self, meta: _SandboxMeta, *, readers: tuple[str, ...] = (), writers: tuple[str, ...] = ()
	):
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
		stored = {"name": record_id, "modified": "2026-12-25 10:55:00", **fields_map}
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

		def has_permission(
			doctype: str, ptype: str = "read", doc=None, user: str | None = None, **_kwargs
		) -> bool:
			effective_user = user or frappe_stand_in.session.user
			doc_id = getattr(doc, "name", doc) if doc is not None else None
			if not site.doctype_permissions.get((effective_user, doctype, ptype), False):
				return False
			if doc_id is None:
				return True
			acl = site.record_readers if ptype == "read" else site.record_writers
			return effective_user in acl.get((doctype, str(doc_id)), set())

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
			get_list=lambda *_args, **_kwargs: [],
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
			if isinstance(site.gateway_reply, Exception):
				raise site.gateway_reply
			if callable(site.gateway_reply):
				reply_payload = site.gateway_reply(route, messages, schema)
			elif isinstance(site.gateway_reply, dict):
				reply_payload = json.dumps(site.gateway_reply, ensure_ascii=False)
			else:
				reply_payload = "" if site.gateway_reply is None else str(site.gateway_reply)
			return {
				"api": "sample",
				"model": "sample",
				"text": reply_payload,
				"tool_calls": list(site.gateway_tool_calls),
				"usage": {"input": 18, "output": 8},
			}

		frappe_utils = types.ModuleType("frappe.utils")
		frappe_utils.get_system_timezone = lambda: "Europe/Istanbul"
		frappe_stand_in.__path__ = []
		frappe_stand_in.utils = frappe_utils

		gateway_api.complete = complete
		gateway_pkg = types.ModuleType("platform_core.model_gateway")
		gateway_pkg.api = gateway_api
		return frappe_stand_in, frappe_utils, gateway_pkg, gateway_api

	def activate(self, test_case: unittest.TestCase):
		frappe_stand_in, frappe_utils, gateway_pkg, gateway_api = self.build_frappe_and_gateway()
		test_case.enterContext(
			patch.dict(
				sys.modules,
				{
					"frappe": frappe_stand_in,
					"frappe.utils": frappe_utils,
					"platform_core.model_gateway": gateway_pkg,
					"platform_core.model_gateway.api": gateway_api,
				},
			)
		)
		from platform_core.shell.session_locale import parse_locale_number

		shell_api = types.ModuleType("platform_core.shell.api")
		shell_api.parse_locale_number = parse_locale_number
		test_case.enterContext(patch.dict(sys.modules, {"platform_core.shell.api": shell_api}))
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


class TestCC126ANinetyConfidenceEightyThreshold(unittest.TestCase):
	"""CC-126-A: isolated cc-126 arena for ninety percent confidence against eighty threshold."""

	USER = "cc126a.operator@example.test"
	DOCTYPE = "CC126A Delivery Note"
	ROUTE = "cc126-a-extraction-route"
	EXTRACTED_WAREHOUSE = "ANK-MERKEZ-01"

	@staticmethod
	def _secret_type() -> str:
		return "".join(("Pass", "word"))

	def setUp(self):
		self.fixture_marker = "fixture-private-marker-a"
		self.source_paragraph = (
			"Sevkiyat belgesi incelendi. Teslim deposu ANK-MERKEZ-01 olarak belirtildi. "
			"Iletisim: saha.sorumlusu@example.test"
		)
		self.site = CC126CompanySite(
			site_name="cc126-a.localhost",
			session_user=self.USER,
			site_config={
				"sdk_ai_fields": {self.DOCTYPE: ["warehouse_code"]},
				"ai_field_extraction_route": self.ROUTE,
				"ai_field_confidence_thresholds": {self.DOCTYPE: {"warehouse_code": 80}},
			},
			gateway_reply={"extracted": self.EXTRACTED_WAREHOUSE, "confidence": 90},
		)
		self.site.register_doctype(
			_SandboxMeta(
				self.DOCTYPE,
				[
					_make_field("title", "Data"),
					_make_field("warehouse_code", "Data"),
					_make_field("contact_email", "Data", options="Email"),
					_make_field("api_key", self._secret_type()),
				],
			),
			readers=(self.USER,),
			writers=(self.USER,),
		)
		self.note_doc = self.site.add_record(
			self.DOCTYPE,
			"CC126A-DN-001",
			readers=(self.USER,),
			writers=(self.USER,),
			title="Ankara mal kabul",
			warehouse_code="",
			contact_email="saha.sorumlusu@example.test",
			api_key=self.fixture_marker,
		)
		self.sdk, self.field_rules = self.site.activate(self)

	def test_cc_126_a_ninety_percent_confidence_with_eighty_threshold_is_suggested_ready_for_review(self):
		with self.assertNoLogs(level=logging.DEBUG):
			extraction = self.sdk.extract_field(self.note_doc, "warehouse_code", self.source_paragraph)

		self.assertEqual(extraction["type"], "field-extraction")
		self.assertEqual(extraction["field"], "warehouse_code")
		self.assertEqual(extraction["suggested"], self.EXTRACTED_WAREHOUSE)
		self.assertIsNone(extraction["review_candidate"])
		self.assertEqual(extraction["confidence"], 90)
		self.assertEqual(extraction["min_confidence"], 80)
		self.assertTrue(extraction["meets_threshold"])
		self.assertEqual(extraction["status"], "ready_for_review")
		self.assertEqual(extraction["label"], "ready_for_review")
		self.assertFalse(extraction["separated_for_review"])
		self.assertTrue(extraction["approval_required"])
		self.assertEqual(extraction["version"], self.note_doc.modified)

		# Outbound request treats the input as data, disables tools and masks personal email text.
		self.assertEqual(len(self.site.gateway_calls), 1)
		outbound_call = self.site.gateway_calls[0]
		self.assertEqual(outbound_call["route"], self.ROUTE)
		self.assertEqual(outbound_call["tools"], [])
		user_payload = json.loads(outbound_call["messages"][1]["content"])
		self.assertEqual(user_payload["content_role"], "data")
		self.assertNotIn("saha.sorumlusu@example.test", json.dumps(outbound_call, ensure_ascii=False))
		self.assertNotIn(self.fixture_marker, json.dumps(outbound_call, ensure_ascii=False))

		# Ready suggestion flows cleanly into the user-approved preview contract without saving.
		preview_node = self.sdk.preview(
			self.note_doc,
			{"field": extraction["field"], "text": extraction["suggested"]},
			extraction["version"],
		)
		self.assertEqual(
			preview_node,
			{
				"type": "text-preview",
				"field": "warehouse_code",
				"text": self.EXTRACTED_WAREHOUSE,
				"version": self.note_doc.modified,
			},
		)

		# Out-of-scope guardrails: stored record is untouched and no raw data reaches logs.
		self.assertEqual(self.note_doc.warehouse_code, "")
		self.note_doc.save.assert_not_called()
		self.assertEqual(self.site.error_logs, [])

	def test_cc_126_a_below_threshold_extraction_is_separated_for_review(self):
		self.site.gateway_reply = {"extracted": self.EXTRACTED_WAREHOUSE, "confidence": 65}

		with self.assertNoLogs(level=logging.DEBUG):
			extraction = self.sdk.extract_field(self.note_doc, "warehouse_code", self.source_paragraph)

		self.assertIsNone(extraction["suggested"])
		self.assertEqual(extraction["review_candidate"], self.EXTRACTED_WAREHOUSE)
		self.assertEqual(extraction["confidence"], 65)
		self.assertEqual(extraction["min_confidence"], 80)
		self.assertFalse(extraction["meets_threshold"])
		self.assertEqual(extraction["status"], "needs_review")
		self.assertEqual(extraction["label"], "low_confidence")
		self.assertTrue(extraction["separated_for_review"])
		self.assertTrue(extraction["approval_required"])

		# Because `suggested` is None, an uninspected low-confidence extraction cannot enter preview.
		with self.assertRaises(ValueError):
			self.sdk.preview(
				self.note_doc,
				{"field": extraction["field"], "text": extraction["suggested"]},
				extraction["version"],
			)
		self.assertEqual(self.note_doc.warehouse_code, "")
		self.note_doc.save.assert_not_called()


class TestCC126BMissingConfidenceScore(unittest.TestCase):
	"""CC-126-B: isolated cc-126 arena testing an extraction where the confidence score is missing."""

	USER = "cc126b.reviewer@example.test"
	DOCTYPE = "CC126B Dispatch Order"
	ROUTE = "cc126-b-extraction-route"
	EXTRACTED_REFERENCE = "TR-KARGO-404"

	def setUp(self):
		self.source_paragraph = "Kargo takip fisi uzerinde referans TR-KARGO-404 okundu."
		self.site = CC126CompanySite(
			site_name="cc126-b.localhost",
			session_user=self.USER,
			site_config={
				"sdk_ai_fields": {self.DOCTYPE: ["carrier_reference"]},
				"ai_field_extraction_route": self.ROUTE,
				"ai_field_confidence_thresholds": {self.DOCTYPE: {"carrier_reference": 80}},
			},
			gateway_reply={"extracted": self.EXTRACTED_REFERENCE},
		)
		self.site.register_doctype(
			_SandboxMeta(
				self.DOCTYPE,
				[
					_make_field("title", "Data"),
					_make_field("carrier_reference", "Data"),
				],
			),
			readers=(self.USER,),
			writers=(self.USER,),
		)
		self.order_doc = self.site.add_record(
			self.DOCTYPE,
			"CC126B-ORD-001",
			readers=(self.USER,),
			writers=(self.USER,),
			title="Izmir sevkiyat emri",
			carrier_reference="",
		)
		self.sdk, self.field_rules = self.site.activate(self)

	def test_cc_126_b_missing_confidence_score_never_shows_definite_result_label(self):
		with self.assertNoLogs(level=logging.DEBUG):
			extraction = self.sdk.extract_field(self.order_doc, "carrier_reference", self.source_paragraph)

		self.assertIsNone(extraction["confidence"])
		self.assertEqual(extraction["min_confidence"], 80)
		self.assertFalse(extraction["meets_threshold"])
		self.assertEqual(extraction["status"], "needs_review")
		self.assertEqual(extraction["label"], "unverified")
		self.assertNotIn(extraction["label"], DEFINITE_LABELS)
		self.assertTrue(extraction["separated_for_review"])
		self.assertIsNone(extraction["suggested"])
		self.assertEqual(extraction["review_candidate"], self.EXTRACTED_REFERENCE)
		self.assertTrue(extraction["approval_required"])

		# Guardrails: record stays untouched and no raw data is written to logs.
		self.assertEqual(self.order_doc.carrier_reference, "")
		self.order_doc.save.assert_not_called()
		self.assertEqual(self.site.error_logs, [])

	def test_cc_126_b_null_or_malformed_confidence_also_withholds_definite_label(self):
		for bad_score in (None, "", "high", True, False, -5, 105):
			with self.subTest(bad_score=bad_score):
				self.site.gateway_reply = {"extracted": self.EXTRACTED_REFERENCE, "confidence": bad_score}
				with self.assertNoLogs(level=logging.DEBUG):
					extraction = self.sdk.extract_field(
						self.order_doc, "carrier_reference", self.source_paragraph
					)
				self.assertIsNone(extraction["confidence"])
				self.assertFalse(extraction["meets_threshold"])
				self.assertEqual(extraction["status"], "needs_review")
				self.assertEqual(extraction["label"], "unverified")
				self.assertNotIn(extraction["label"], DEFINITE_LABELS)
				self.assertIsNone(extraction["suggested"])
				self.assertEqual(extraction["review_candidate"], self.EXTRACTED_REFERENCE)
		self.assertEqual(self.order_doc.carrier_reference, "")
		self.order_doc.save.assert_not_called()


class TestCC126ThresholdsPermissionsLocaleAndOop(unittest.TestCase):
	"""Guardrails: per-field thresholds, Turkish locale formatting, fail-closed access and OOP."""

	USER = "cc126c.member@example.test"
	OTHER_SITE_USER = "cc126c.other@example.test"
	DOCTYPE = "CC126C Expense Claim"
	ROUTE = "cc126-c-extraction-route"

	def setUp(self):
		self.other_company_site = CC126CompanySite(
			site_name="cc126-c-other.localhost",
			session_user=self.OTHER_SITE_USER,
			site_config={
				"sdk_ai_fields": {self.DOCTYPE: ["city", "quoted_total"]},
				"ai_field_confidence_thresholds": {self.DOCTYPE: {"city": 50}},
			},
		)
		self.site = CC126CompanySite(
			site_name="cc126-c-alpha.localhost",
			session_user=self.USER,
			site_config={
				"sdk_ai_fields": {self.DOCTYPE: ["city", "quoted_total"]},
				"ai_field_extraction_route": self.ROUTE,
				"ai_field_confidence_thresholds": {self.DOCTYPE: {"quoted_total": "82,5"}},
			},
			gateway_reply={"extracted": "1.250,50", "confidence": "90,0"},
		)
		self.site.register_doctype(
			_SandboxMeta(
				self.DOCTYPE,
				[
					_make_field("title", "Data"),
					_make_field("city", "Data", ai_min_confidence=85),
					_make_field("quoted_total", "Currency", precision="2"),
					_make_field("locked_code", "Data", read_only=1),
				],
			),
			readers=(self.USER,),
			writers=(self.USER,),
		)
		self.claim_doc = self.site.add_record(
			self.DOCTYPE,
			"CC126C-CLM-001",
			readers=(self.USER,),
			writers=(self.USER,),
			title="Bursa saha ziyareti",
			city="",
			quoted_total="0.00",
			locked_code="FIXED",
		)
		self.sdk, self.field_rules = self.site.activate(self)

	def test_turkish_decimal_threshold_and_currency_draft_are_preserved(self):
		extraction = self.sdk.extract_field(
			self.claim_doc,
			"quoted_total",
			"Teklif toplami 1.250,50 TL olarak hesaplandi.",
		)
		self.assertEqual(extraction["status"], "ready_for_review")
		self.assertEqual(extraction["suggested"], "1250.50")
		self.assertEqual(Decimal(extraction["suggested"]), Decimal("1250.50"))
		self.assertEqual(extraction["min_confidence"], 82.5)
		self.assertEqual(extraction["confidence"], 90)
		self.assertTrue(extraction["meets_threshold"])
		self.assertEqual(self.claim_doc.quoted_total, "0.00")

		# Field metadata threshold (85) applies on `city`, completely isolated from the other company's 50.
		self.site.gateway_reply = {"extracted": "Bursa", "confidence": 80}
		city_extraction = self.sdk.extract_field(self.claim_doc, "city", "Sehir: Bursa")
		self.assertEqual(city_extraction["min_confidence"], 85)
		self.assertFalse(city_extraction["meets_threshold"])
		self.assertEqual(city_extraction["status"], "needs_review")
		self.assertEqual(city_extraction["label"], "low_confidence")
		self.assertIsNone(city_extraction["suggested"])
		self.assertEqual(city_extraction["review_candidate"], "Bursa")

	def test_invalid_threshold_configuration_fails_closed(self):
		for invalid_threshold in (0, -10, 101, "invalid", True):
			with self.subTest(invalid_threshold=invalid_threshold):
				self.site.site_config["ai_field_confidence_thresholds"] = {
					self.DOCTYPE: {"city": invalid_threshold}
				}
				with self.assertRaises(ValueError):
					self.sdk.extract_field(self.claim_doc, "city", "Sehir: Bursa")
		self.assertEqual(self.site.gateway_calls, [])

	def test_no_permission_or_disabled_field_sends_nothing_to_model(self):
		# Field excluded from `sdk_ai_fields`: blocked before any outbound model call.
		self.site.site_config["sdk_ai_fields"] = {self.DOCTYPE: []}
		with self.assertRaises(PermissionError):
			self.sdk.extract_field(self.claim_doc, "city", "Sehir: Bursa")
		self.assertEqual(self.site.gateway_calls, [])

		# Read-only field cannot be extracted even if added to `sdk_ai_fields`.
		self.site.site_config["sdk_ai_fields"] = {self.DOCTYPE: ["city", "locked_code"]}
		with self.assertRaises(PermissionError):
			self.sdk.extract_field(self.claim_doc, "locked_code", "Kod: YENI")
		self.assertEqual(self.site.gateway_calls, [])

		# User without write permission on the document sends nothing to the model.
		self.site.record_writers[(self.DOCTYPE, self.claim_doc.name)].clear()
		with self.assertRaises(PermissionError):
			self.sdk.extract_field(self.claim_doc, "city", "Sehir: Bursa")
		self.assertEqual(self.site.gateway_calls, [])

	def test_blank_input_and_model_absent_return_safe_fallbacks_without_gateway_call(self):
		blank_reply = self.sdk.extract_field(self.claim_doc, "city", "   \n  ")
		self.assertEqual(blank_reply["status"], "empty")
		self.assertIsNone(blank_reply["suggested"])
		self.assertIsNone(blank_reply["review_candidate"])
		self.assertEqual(self.site.gateway_calls, [])

		# Without a model route, `schema` returns manual controls when AI fields are cleared,
		# and `extract_field` returns manual mode without calling a model when route is absent.
		self.site.site_config.pop("ai_field_extraction_route", None)
		manual_reply = self.sdk.extract_field(self.claim_doc, "city", "Sehir: Bursa")
		self.assertEqual(manual_reply["status"], "manual")
		self.assertEqual(manual_reply["label"], "manual")
		self.assertIsNone(manual_reply["suggested"])
		self.assertEqual(self.site.gateway_calls, [])

		# Direct `platform_core.ai.fields.extract_field` entry point handles TimeoutError cleanly.
		def raise_timeout(**_kwargs):
			raise TimeoutError("gateway timed out")

		timeout_reply = self.field_rules.extract_field(
			self.claim_doc, "city", "Sehir: Bursa", extractor=raise_timeout
		)
		self.assertEqual(timeout_reply["status"], "timeout")
		self.assertEqual(timeout_reply["label"], "manual")
		self.assertIsNone(timeout_reply["suggested"])
		self.assertIsNone(timeout_reply["review_candidate"])

		self.site.site_config.clear()
		nodes = self.sdk.schema(self.claim_doc)
		self.assertTrue(all(node["mode"] == "manual" for node in nodes))

	def test_revoked_permission_during_call_and_unexpected_tool_call_are_refused(self):
		self.site.gateway_tool_calls = [{"name": "plt_delete_document"}]
		with self.assertRaises(ValueError):
			self.sdk.extract_field(self.claim_doc, "city", "Sehir: Bursa")

		self.site.gateway_tool_calls = []

		def revoke_write_during_call(_route, _messages, _schema):
			self.site.record_writers[(self.DOCTYPE, self.claim_doc.name)].clear()
			return json.dumps({"extracted": "Bursa", "confidence": 95})

		self.site.gateway_reply = revoke_write_during_call
		with self.assertRaises(PermissionError):
			self.sdk.extract_field(self.claim_doc, "city", "Sehir: Bursa")

	def test_oop_services_validate_injected_collaborators(self):
		policies = self.field_rules.field_policy_service()
		thresholds = self.field_rules.FieldConfidenceThresholdPolicy()
		with self.assertRaises(TypeError):
			self.field_rules.FieldConfidenceThresholdPolicy(config_reader="not-callable")
		with self.assertRaises(ValueError):
			self.field_rules.FieldConfidenceThresholdPolicy(default_threshold=0)
		with self.assertRaises(ValueError):
			self.field_rules.GatewayFieldExtractor("   ")
		with self.assertRaises(TypeError):
			self.field_rules.GatewayFieldExtractor("cc126-route", complete_fn="not-callable")
		with self.assertRaises(TypeError):
			self.field_rules.FieldExtractionService(None, thresholds, None)
		with self.assertRaises(TypeError):
			self.field_rules.FieldExtractionService(policies, None, None)
		with self.assertRaises(TypeError):
			self.field_rules.FieldExtractionService(policies, thresholds, object())
		with self.assertRaises(TypeError):
			self.field_rules.FieldExtractionService(policies, thresholds, None, number_builder=object())


if __name__ == "__main__":
	unittest.main()
