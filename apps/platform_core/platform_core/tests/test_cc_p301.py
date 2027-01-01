# SPDX-License-Identifier: MIT
"""CC-P301: select prompt templates by user locale and separate usage totals by locale.

Each acceptance case runs in its own isolated cc-p301 trial site with synthetic users,
stored prompt templates, usage logs, and a local fake model provider. No request contacts
an external network service.

- CC-P301-A: a tr-TR user calls completion on a site that only has a published tr template.
  The gateway selects and pins the tr template.
- CC-P301-B: a user whose language has no template calls completion. The gateway falls back
  to the published en-GB template.
- CC-P301-C: the same request is sent in two languages. The usage log records the locale of
  each attempt and the usage summary separates token counts by locale.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if str(Path(__file__).resolve().parents[2]) not in sys.path:
	sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from platform_core.tests.cc_p301_stand_ins import (
	APP_ROOT,
	FIXED_NOW,
	PACKAGE_ROOT,
	REAL_FRAPPE,
	_CastColumn,
	_DoesNotExistError,
	_install_stand_ins_if_needed,
	_LockError,
	_PermissionError,
	_RedisError,
	_stand_in_module,
	_StandInDocument,
	_TableRef,
	_ValidationError,
)
from platform_core.tests.cc_p301_trial_site import (
	_UNSET,
	NO_OAUTH_ADDRESS,
	PERMITTED_USAGE_FIELDS,
	CCP301TrialSite,
	FakeLocaleModelProvider,
	_local_attribute,
	_trial_target,
	_TrialCache,
	_TrialLock,
	_TrialUsageQuery,
)

_install_stand_ins_if_needed()

import frappe

from platform_core.api import model as model_endpoint
from platform_core.model_gateway import api as gateway_api
from platform_core.model_gateway import (
	gateway,
	ledger,
	policy,
	prompt_templates,
	providers,
	usage,
)
from platform_core.model_gateway.doctype.plt_ai_prompt_template.plt_ai_prompt_template import (
	PLTAIPromptTemplate,
)

USER_MESSAGES = [{"role": "user", "content": "Order 4820 arrives on Thursday."}]
COMPLETE_PATH = "/api/method/platform_core.api.model.complete"
USAGE_SUMMARY_PATH = "/api/method/platform_core.api.model.usage_summary"
TEMPLATE_SCHEMA_PATH = (
	PACKAGE_ROOT / "model_gateway" / "doctype" / "plt_ai_prompt_template" / "plt_ai_prompt_template.json"
)
USAGE_LOG_SCHEMA_PATH = (
	PACKAGE_ROOT / "model_gateway" / "doctype" / "plt_ai_usage_log" / "plt_ai_usage_log.json"
)

__all__ = [
	"APP_ROOT",
	"COMPLETE_PATH",
	"FIXED_NOW",
	"NO_OAUTH_ADDRESS",
	"PACKAGE_ROOT",
	"PERMITTED_USAGE_FIELDS",
	"REAL_FRAPPE",
	"TEMPLATE_SCHEMA_PATH",
	"USAGE_LOG_SCHEMA_PATH",
	"USAGE_SUMMARY_PATH",
	"USER_MESSAGES",
	"CCP301TrialSite",
	"FakeLocaleModelProvider",
	"LocalizedPromptTemplateAndUsageTests",
	"PLTAIPromptTemplate",
	"frappe",
	"gateway",
	"gateway_api",
	"ledger",
	"model_endpoint",
	"policy",
	"prompt_templates",
	"providers",
	"usage",
]


class LocalizedPromptTemplateAndUsageTests(unittest.TestCase):
	def _validate_contract_if_available(
		self,
		endpoint_path: str,
		status_code: int,
		body: dict,
		request_body: dict | None = None,
	) -> None:
		if any(importlib.util.find_spec(pkg) is None for pkg in ("jsonschema", "referencing", "yaml")):
			return
		from platform_core.model_gateway.tests.contract_validation import GatewayContract

		contract = GatewayContract()
		if request_body is not None:
			contract.validate_request(endpoint_path, "POST", request_body)
		contract.validate_response(endpoint_path, "POST", status_code, {"message": body})

	def test_prompt_template_doctype_declares_locale_field_with_description(self):
		template_schema = json.loads(TEMPLATE_SCHEMA_PATH.read_text(encoding="utf-8"))
		self.assertIn("locale", template_schema["field_order"])
		template_fields = {entry["fieldname"]: entry for entry in template_schema["fields"]}
		self.assertIn("locale", template_fields)
		locale_field = template_fields["locale"]
		self.assertIsInstance(locale_field.get("description"), str)
		self.assertTrue(locale_field["description"].strip())

		usage_schema = json.loads(USAGE_LOG_SCHEMA_PATH.read_text(encoding="utf-8"))
		self.assertIn("locale", usage_schema["field_order"])
		usage_fields = {entry["fieldname"]: entry for entry in usage_schema["fields"]}
		self.assertIn("locale", usage_fields)
		self.assertTrue(usage_fields["locale"].get("description", "").strip())

	def test_cc_p301_a_tr_tr_user_selects_tr_template_when_only_tr_exists(self):
		with CCP301TrialSite("cc-p301-a.test") as trial_site:
			caller = trial_site.add_user("ayse@cc-p301-a.test", language="tr-TR")
			trial_site.sign_in(caller)
			trial_site.store_template(
				"shipment-brief",
				1,
				"Sevkiyat notunu {department} ekibi icin ozetleyin.",
				locale="tr",
				status="published",
			)
			request_payload = {
				"route": "cc-p301-route",
				"messages": USER_MESSAGES,
				"limit": 64,
				"template_id": "shipment-brief",
				"template_variables": {"department": "depo"},
			}
			reply = model_endpoint.complete(
				"cc-p301-route",
				USER_MESSAGES,
				limit=64,
				template_id="shipment-brief",
				template_variables={"department": "depo"},
			)

		self.assertEqual(trial_site.response_box.http_status_code, 200)
		self.assertEqual(reply["template_id"], "shipment-brief")
		self.assertEqual(reply["template_version"], 1)
		self.assertEqual(reply["template_locale"], "tr")
		self.assertEqual(len(FakeLocaleModelProvider.recorded_calls), 1)
		outbound_messages = FakeLocaleModelProvider.recorded_calls[0][2]
		self.assertEqual(
			outbound_messages[0],
			{"role": "system", "content": "Sevkiyat notunu depo ekibi icin ozetleyin."},
		)
		self.assertEqual(len(trial_site.usage_logs), 1)
		recorded_log = next(iter(trial_site.usage_logs.values()))
		self.assertEqual(recorded_log["locale"], "tr-TR")
		self.assertEqual(recorded_log["template_locale"], "tr")
		self._validate_contract_if_available(COMPLETE_PATH, 200, reply, request_payload)

	def test_cc_p301_b_missing_user_language_falls_back_to_en_gb_template(self):
		with CCP301TrialSite("cc-p301-b.test") as trial_site:
			caller = trial_site.add_user("claire@cc-p301-b.test", language="de-DE")
			trial_site.sign_in(caller)
			trial_site.store_template(
				"shipment-brief",
				1,
				"Summarise the shipment note for {department} in British English.",
				locale="en-GB",
				status="published",
			)
			trial_site.store_template(
				"shipment-brief",
				1,
				"Sevkiyat notunu {department} ekibi icin ozetleyin.",
				locale="tr",
				status="published",
			)
			reply = model_endpoint.complete(
				"cc-p301-route",
				USER_MESSAGES,
				limit=64,
				template_id="shipment-brief",
				template_variables={"department": "warehouse"},
			)

		self.assertEqual(trial_site.response_box.http_status_code, 200)
		self.assertEqual(reply["template_id"], "shipment-brief")
		self.assertEqual(reply["template_version"], 1)
		self.assertEqual(reply["template_locale"], "en-GB")
		self.assertEqual(len(FakeLocaleModelProvider.recorded_calls), 1)
		self.assertEqual(
			FakeLocaleModelProvider.recorded_calls[0][2][0]["content"],
			"Summarise the shipment note for warehouse in British English.",
		)
		recorded_log = next(iter(trial_site.usage_logs.values()))
		self.assertEqual(recorded_log["locale"], "de-DE")
		self.assertEqual(recorded_log["template_locale"], "en-GB")
		self._validate_contract_if_available(COMPLETE_PATH, 200, reply)

	def test_selection_order_prefers_exact_tag_then_language_root_then_en_gb(self):
		with CCP301TrialSite("cc-p301-order.test") as trial_site:
			tr_region_user = trial_site.add_user("tr.region@cc-p301-order.test", language="tr-TR")
			tr_root_user = trial_site.add_user("tr.root@cc-p301-order.test", language="tr")
			unset_user = trial_site.add_user("default@cc-p301-order.test", language=None)
			trial_site.store_template(
				"dispatch-check",
				3,
				"British English fallback v3.",
				locale="en-GB",
				status="published",
			)
			trial_site.store_template(
				"dispatch-check",
				2,
				"Turkish root template v2.",
				locale="tr",
				status="published",
			)
			trial_site.store_template(
				"dispatch-check",
				1,
				"Turkish regional template v1.",
				locale="tr-TR",
				status="published",
			)
			trial_site.store_template(
				"dispatch-check",
				4,
				"Unpublished regional draft v4.",
				locale="tr-TR",
				status="draft",
			)

			trial_site.sign_in(tr_region_user)
			regional_reply = model_endpoint.complete(
				"cc-p301-route",
				USER_MESSAGES,
				limit=64,
				template_id="dispatch-check",
			)

			trial_site.sign_in(tr_root_user)
			root_reply = model_endpoint.complete(
				"cc-p301-route",
				USER_MESSAGES,
				limit=64,
				template_id="dispatch-check",
			)

			trial_site.sign_in(unset_user)
			default_reply = model_endpoint.complete(
				"cc-p301-route",
				USER_MESSAGES,
				limit=64,
				template_id="dispatch-check",
			)

		self.assertEqual(
			(regional_reply["template_locale"], regional_reply["template_version"]),
			("tr-TR", 1),
		)
		self.assertEqual(
			(root_reply["template_locale"], root_reply["template_version"]),
			("tr", 2),
		)
		self.assertEqual(
			(default_reply["template_locale"], default_reply["template_version"]),
			("en-GB", 3),
		)
		sent_prompts = [call[2][0]["content"] for call in FakeLocaleModelProvider.recorded_calls]
		self.assertEqual(
			sent_prompts,
			[
				"Turkish regional template v1.",
				"Turkish root template v2.",
				"British English fallback v3.",
			],
		)

	def test_cc_p301_c_same_request_in_two_languages_separates_tokens_in_usage_summary(self):
		with CCP301TrialSite("cc-p301-c.test") as trial_site:
			FakeLocaleModelProvider.token_schedule = {
				"[TR]": (28, 11),
				"[EN-GB]": (16, 6),
			}
			turkish_caller = trial_site.add_user("deniz@cc-p301-c.test", language="tr-TR")
			british_caller = trial_site.add_user("oliver@cc-p301-c.test", language="en-GB")
			ai_supervisor = trial_site.add_user(
				"supervisor@cc-p301-c.test",
				language="en-GB",
				roles=("PLT AI Manager",),
			)
			trial_site.store_template(
				"shipment-brief",
				1,
				"[TR] Sevkiyat ozetini {department} icin hazirla.",
				locale="tr",
				status="published",
			)
			trial_site.store_template(
				"shipment-brief",
				1,
				"[EN-GB] Prepare the shipment brief for {department}.",
				locale="en-GB",
				status="published",
			)

			for active_caller in (turkish_caller, british_caller):
				trial_site.sign_in(active_caller)
				completion_reply = model_endpoint.complete(
					"cc-p301-route",
					USER_MESSAGES,
					limit=64,
					template_id="shipment-brief",
					template_variables={"department": "logistics"},
				)
				self.assertEqual(trial_site.response_box.http_status_code, 200)
				self.assertIn("usage", completion_reply)

			trial_site.sign_in(ai_supervisor)
			summary_payload = model_endpoint.usage_summary()

		self.assertEqual(trial_site.response_box.http_status_code, 200)
		self._validate_contract_if_available(USAGE_SUMMARY_PATH, 200, summary_payload, {})
		by_locale = {entry["locale"]: entry for entry in summary_payload["locales"]}
		self.assertEqual(set(by_locale), {"en-GB", "tr-TR"})
		self.assertEqual(
			(
				by_locale["tr-TR"]["requests"],
				by_locale["tr-TR"]["input_tokens"],
				by_locale["tr-TR"]["output_tokens"],
			),
			(1, 28, 11),
		)
		self.assertEqual(
			(
				by_locale["en-GB"]["requests"],
				by_locale["en-GB"]["input_tokens"],
				by_locale["en-GB"]["output_tokens"],
			),
			(1, 16, 6),
		)
		self.assertEqual(len(summary_payload["team"]), 1)
		team_total = summary_payload["team"][0]
		self.assertEqual(
			(team_total["requests"], team_total["input_tokens"], team_total["output_tokens"]),
			(2, 44, 17),
		)

	def test_usage_summary_enforces_manager_role_and_locale_field_permission(self):
		with CCP301TrialSite("cc-p301-auth.test") as trial_site:
			regular_caller = trial_site.add_user("caller@cc-p301-auth.test", language="tr-TR")
			ai_supervisor = trial_site.add_user(
				"supervisor@cc-p301-auth.test",
				language="en-GB",
				roles=("PLT AI Manager",),
			)
			trial_site.sign_in(regular_caller)
			with self.assertRaises(frappe.PermissionError):
				model_endpoint.usage_summary()

			trial_site.sign_in(ai_supervisor)
			trial_site.permitted_usage_fields = [
				field_name for field_name in PERMITTED_USAGE_FIELDS if field_name != "locale"
			]
			with self.assertRaises(frappe.PermissionError):
				model_endpoint.usage_summary()

	def test_doctype_validation_and_constructor_injected_locale_service(self):
		existing_rows: list[SimpleNamespace] = []
		with patch.object(
			frappe,
			"get_all",
			side_effect=lambda _dt, filters=None, **kw: [
				row
				for row in existing_rows
				if row.template_id == filters["template_id"]
				and row.locale == filters["locale"]
				and row.version == filters["version"]
				and row.name != filters["name"][1]
			][:1],
		):
			turkish_doc = PLTAIPromptTemplate(
				{
					"name": "tpl-tr-1",
					"doctype": "PLT AI Prompt Template",
					"template_id": "order-note",
					"locale": "tr",
					"version": 1,
					"status": "published",
					"message_role": "system",
					"prompt_content": "Siparis notunu ozetleyin.",
				}
			)
			turkish_doc.validate()
			existing_rows.append(
				SimpleNamespace(name="tpl-tr-1", template_id="order-note", locale="tr", version=1)
			)

			# Same template_id and version in another locale is valid.
			british_doc = PLTAIPromptTemplate(
				{
					"name": "tpl-gb-1",
					"doctype": "PLT AI Prompt Template",
					"template_id": "order-note",
					"locale": "en-GB",
					"version": 1,
					"status": "published",
					"message_role": "system",
					"prompt_content": "Summarise the order note.",
				}
			)
			british_doc.validate()

			# Same template_id, locale, and version is rejected.
			duplicate_tr = PLTAIPromptTemplate(
				{
					"name": "tpl-tr-dup",
					"doctype": "PLT AI Prompt Template",
					"template_id": "order-note",
					"locale": "tr",
					"version": 1,
					"status": "draft",
					"message_role": "system",
					"prompt_content": "Duplicate Turkish version.",
				}
			)
			with self.assertRaises(frappe.ValidationError):
				duplicate_tr.validate()

			bad_locale_doc = PLTAIPromptTemplate(
				{
					"name": "tpl-bad-locale",
					"doctype": "PLT AI Prompt Template",
					"template_id": "order-note",
					"locale": "invalid locale!",
					"version": 2,
					"status": "draft",
					"message_role": "system",
					"prompt_content": "Malformed locale tag.",
				}
			)
			with self.assertRaises(frappe.ValidationError):
				bad_locale_doc.validate()

			mutated_locale_doc = PLTAIPromptTemplate(
				{
					"name": "tpl-tr-1",
					"doctype": "PLT AI Prompt Template",
					"template_id": "order-note",
					"locale": "en-GB",
					"version": 1,
					"status": "published",
					"message_role": "system",
					"prompt_content": "Siparis notunu ozetleyin.",
					"_before_save": SimpleNamespace(
						template_id="order-note",
						locale="tr",
						version=1,
						status="published",
						message_role="system",
						prompt_content="Siparis notunu ozetleyin.",
					),
				}
			)
			with self.assertRaises(frappe.ValidationError):
				mutated_locale_doc.validate()

		class StaticLocaleReader(prompt_templates.UserLocaleReader):
			def __init__(self, active_tag: str):
				self._active_tag = active_tag

			def current_locale(self) -> str:
				return self._active_tag

		store = prompt_templates.InMemoryPromptTemplateStore(
			[
				prompt_templates.PromptTemplate(
					template_id="greeting",
					locale="en-GB",
					version=1,
					content="Good morning, {person}.",
					status="published",
				),
				prompt_templates.PromptTemplate(
					template_id="greeting",
					locale="tr",
					version=1,
					content="Gunaydin, {person}.",
					status="published",
				),
			]
		)
		injected_service = prompt_templates.PromptTemplateService(
			store,
			locale_reader=StaticLocaleReader("tr-TR"),
		)
		with CCP301TrialSite("cc-p301-injected.test") as trial_site:
			caller = trial_site.add_user("injected@cc-p301-injected.test", language="en-GB")
			trial_site.sign_in(caller)
			injected_reply = gateway_api.complete(
				"cc-p301-route",
				USER_MESSAGES,
				limit=64,
				template_id="greeting",
				template_variables={"person": "Ece"},
				template_service=injected_service,
			)
		self.assertEqual(injected_reply["template_locale"], "tr")
		self.assertEqual(
			FakeLocaleModelProvider.recorded_calls[0][2][0]["content"],
			"Gunaydin, Ece.",
		)


if __name__ == "__main__":
	unittest.main()
