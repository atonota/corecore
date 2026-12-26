# SPDX-License-Identifier: MIT
"""CC-P265: validate billing address format and postal code by billing country.

Expected behaviour comes from task CC-P265 and `contracts/billing_identity.schema.json`:

- `x-address-formats` defines priority market formats (`TR`, `DE`, `GB`, `US`, `JP`) and `default`
  from `google/libaddressinput` (Apache-2.0), carrying field order, required fields and postal code
  pattern.
- `platform_core.api.billing.get_address_format` returns the validated address form format and
  registered GenUI base field components for a billing country without calling any external service.
- CC-P265-A: a German (`DE`) address with a 4-digit postal code is refused by the server with 422.
- CC-P265-B: a United Kingdom (`GB`) address with postal code `SW1A 1AA` is accepted.
- CC-P265-C: an unlisted country uses the `default` format and returns no error.

Each test builds an isolated `CCP265Sandbox` trial site (`cc-p265-*.test`) with synthetic users,
company memberships and draft storage. No external address validation service is called.
"""

# ruff: noqa: RUF001

from __future__ import annotations

import importlib
import importlib.util
import sys
import types
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]


def _has_real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()


class StandInPermissionError(PermissionError):
	http_status_code = 403


class StandInValidationError(ValueError):
	http_status_code = 417


def _module(name: str, **attributes: object) -> types.ModuleType:
	created = types.ModuleType(name)
	created.__dict__.update(attributes)
	return created


def _stand_ins() -> dict[str, types.ModuleType]:
	def decorator(*_args: object, **_kwargs: object):
		return lambda function: function

	def throw(message: str, exc: type[BaseException] = StandInValidationError) -> None:
		raise exc(message)

	frappe_utils = _module(
		"frappe.utils",
		now_datetime=lambda: datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc),
	)
	frappe_module = _module(
		"frappe",
		whitelist=decorator,
		_=lambda text, context=None: text,
		throw=throw,
		log_error=lambda **_kwargs: None,
		PermissionError=StandInPermissionError,
		ValidationError=StandInValidationError,
		conf={},
		form_dict={},
		session=SimpleNamespace(user="Guest"),
		local=SimpleNamespace(site="cc-p265.test", lang="en", response={}),
		db=SimpleNamespace(exists=lambda *_args, **_kwargs: None),
		has_permission=lambda *_args, **_kwargs: False,
		utils=frappe_utils,
	)
	api_package = _module("platform_core.api")
	api_package.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe_module,
		"frappe.utils": frappe_utils,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
		"platform_core.api": api_package,
	}


def _load_modules():
	names = (
		"platform_core.billing_identity",
		"platform_core.identity.site_membership",
		"platform_core.api.billing",
	)
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in names)
	with patch.dict(sys.modules, _stand_ins()):
		return tuple(importlib.import_module(name) for name in names)


class TrialSiteDatabase:
	"""In-memory membership, district catalogue and draft records for one cc-p265 trial site."""

	def __init__(
		self,
		company: str,
		members: set[str],
		districts: set[tuple[str, str]] | None = None,
	) -> None:
		self.company = company
		self.members = set(members)
		self.districts = set(districts or ())
		self.inserted_docs: list[dict[str, object]] = []

	def exists(self, doctype: str, filters: object = None) -> str | bool | None:
		if doctype == "PLT Organization Membership" and isinstance(filters, dict):
			member = filters.get("user")
			organization = filters.get("organization")
			status = filters.get("status")
			if organization == self.company and status == "active" and member in self.members:
				return f"membership-{member}"
			return None
		if doctype == "DocType" and filters == "TRL District":
			return bool(self.districts)
		if doctype == "TRL District" and isinstance(filters, dict):
			if filters == {"enabled": 1}:
				return bool(self.districts)
			pair = (str(filters.get("province", "")), str(filters.get("district", "")))
			return filters.get("enabled") == 1 and pair in self.districts
		return None


class CCP265Sandbox:
	"""Isolated cc-p265 trial site running product entry points with synthetic company state."""

	def __init__(
		self,
		site: str,
		company: str,
		caller: str,
		*,
		member: bool = True,
		catalogue_ready: bool = False,
		districts: set[tuple[str, str]] | None = None,
	) -> None:
		self.billing_identity, self.site_membership, self.billing_api = _load_modules()
		self.site = site
		self.company = company
		self.caller = caller
		members = {caller} if member and caller not in {"", "Guest"} else set()
		self.db = TrialSiteDatabase(company, members, districts)
		self.response: dict[str, object] = {}
		self.conf: dict[str, object] = {
			"keycloak_organization_id": company,
			"trl_address_catalogue_ready": catalogue_ready,
		}
		self.form_dict: dict[str, object] = {}

	@staticmethod
	def _throw(message: str, exc: type[BaseException] = StandInValidationError) -> None:
		raise exc(message)

	def _frappe_double(self) -> SimpleNamespace:
		def build_doc(fields: dict[str, object]) -> SimpleNamespace:
			def insert() -> SimpleNamespace:
				saved = dict(fields)
				self.db.inserted_docs.append(saved)
				return SimpleNamespace(**saved)

			return SimpleNamespace(insert=insert)

		return SimpleNamespace(
			conf=self.conf,
			form_dict=self.form_dict,
			session=SimpleNamespace(user=self.caller),
			local=SimpleNamespace(site=self.site, lang="en", response=self.response),
			db=self.db,
			has_permission=lambda doctype, ptype="read", doc=None, user=None, **_kw: (
				doctype == "User"
				and ptype == "read"
				and user not in {None, "", "Guest"}
				and doc == user
			),
			get_doc=build_doc,
			log_error=lambda **_kwargs: None,
			_=lambda text, context=None: text,
			throw=self._throw,
			PermissionError=self.billing_api.frappe.PermissionError,
			ValidationError=self.billing_identity.frappe.ValidationError,
		)

	def read_address_format(self, billing_country: str, **extra_query: object) -> dict[str, object]:
		self.response.clear()
		self.form_dict.clear()
		self.form_dict.update({"billing_country": billing_country, **extra_query})
		fake_frappe = self._frappe_double()
		with ExitStack() as stack:
			for target_module in (self.billing_identity, self.site_membership, self.billing_api):
				stack.enter_context(patch.object(target_module, "frappe", fake_frappe))
			entry = getattr(
				self.billing_api.get_address_format,
				"__wrapped__",
				self.billing_api.get_address_format,
			)
			return entry(billing_country=billing_country)

	def save_billing_draft(self, billing_payload: dict[str, object]):
		self.response.clear()
		fake_frappe = self._frappe_double()
		with ExitStack() as stack:
			for target_module in (self.billing_identity, self.site_membership, self.billing_api):
				stack.enter_context(patch.object(target_module, "frappe", fake_frappe))
			return self.billing_identity.save_draft(
				"ToDo",
				{"description": "cc-p265 billing draft"},
				billing_payload,
				checker=None,
			)


class TestCCP265CountryAddressValidation(unittest.TestCase):
	def test_cc_p265_a_germany_four_digit_postal_code_is_refused(self) -> None:
		sandbox = CCP265Sandbox("cc-p265-a.test", "org-cc-p265-a", "billing@cc-p265-a.test")
		form_spec = sandbox.read_address_format("DE")
		self.assertEqual(form_spec["billing_country"], "DE")
		self.assertEqual(form_spec["format_key"], "DE")
		self.assertEqual(form_spec["fields"], ["line1", "line2", "postal_code", "city"])
		self.assertEqual(form_spec["required"], ["line1", "postal_code", "city"])
		self.assertEqual(form_spec["postal_code_pattern"], "^[0-9]{5}$")

		invalid_de = {
			"party": {"kind": "company", "name": "Beispiel GmbH", "tax_id": None},
			"billing_address": {
				"billing_country": "DE",
				"line1": "Friedrichstrasse 10",
				"postal_code": "1011",
				"city": "Berlin",
			},
		}
		with self.assertRaises(sandbox.billing_identity.BillingIdentityError) as refusal:
			sandbox.save_billing_draft(invalid_de)
		self.assertEqual(refusal.exception.http_status_code, 422)
		self.assertEqual(len(sandbox.db.inserted_docs), 0)
		self.assertEqual(
			sandbox.response["billing_errors"],
			[
				{
					"field": "billing_address.postal_code",
					"code": "invalid",
					"message_key": "Enter a valid postal code for the selected billing country.",
					"message": "Enter a valid postal code for the selected billing country.",
				}
			],
		)

	def test_cc_p265_b_united_kingdom_sw1a_1aa_postal_code_is_accepted(self) -> None:
		sandbox = CCP265Sandbox("cc-p265-b.test", "org-cc-p265-b", "billing@cc-p265-b.test")
		form_spec = sandbox.read_address_format("GB")
		self.assertEqual(form_spec["billing_country"], "GB")
		self.assertEqual(form_spec["format_key"], "GB")
		self.assertEqual(form_spec["fields"], ["line1", "line2", "city", "postal_code"])
		self.assertEqual(form_spec["required"], ["line1", "city", "postal_code"])
		self.assertIsInstance(form_spec["postal_code_pattern"], str)

		valid_gb = {
			"party": {"kind": "company", "name": "Example Holdings Ltd", "tax_id": None},
			"billing_address": {
				"billing_country": "GB",
				"line1": "10 Downing Street",
				"city": "London",
				"postal_code": "SW1A 1AA",
			},
		}
		saved_doc, tax_check = sandbox.save_billing_draft(valid_gb)
		self.assertEqual(saved_doc.doctype, "ToDo")
		self.assertIsNone(tax_check)
		self.assertEqual(len(sandbox.db.inserted_docs), 1)
		self.assertNotIn("billing_errors", sandbox.response)

	def test_cc_p265_c_unlisted_country_uses_default_format_without_error(self) -> None:
		sandbox = CCP265Sandbox("cc-p265-c.test", "org-cc-p265-c", "billing@cc-p265-c.test")
		form_spec = sandbox.read_address_format("SE")
		self.assertEqual(form_spec["billing_country"], "SE")
		self.assertEqual(form_spec["format_key"], "default")
		self.assertEqual(form_spec["fields"], ["line1", "line2", "city", "region", "postal_code"])
		self.assertEqual(form_spec["required"], ["line1", "city"])
		self.assertIsNone(form_spec["postal_code_pattern"])

		unlisted_country_billing = {
			"party": {"kind": "person", "name": "Astrid Lind", "tax_id": None},
			"billing_address": {
				"billing_country": "SE",
				"line1": "Storgatan 1",
				"city": "Stockholm",
			},
		}
		saved_doc, _tax_check = sandbox.save_billing_draft(unlisted_country_billing)
		self.assertEqual(saved_doc.doctype, "ToDo")
		self.assertEqual(len(sandbox.db.inserted_docs), 1)
		self.assertNotIn("billing_errors", sandbox.response)

	def test_priority_markets_us_jp_and_tr_follow_libaddressinput_rules(self) -> None:
		sandbox = CCP265Sandbox(
			"cc-p265-d.test",
			"org-cc-p265-d",
			"billing@cc-p265-d.test",
			catalogue_ready=True,
			districts={("İstanbul", "Kadıköy")},
		)
		us_spec = sandbox.read_address_format("US")
		self.assertEqual(us_spec["fields"], ["line1", "line2", "city", "region", "postal_code"])
		self.assertEqual(us_spec["required"], ["line1", "city", "region", "postal_code"])
		jp_spec = sandbox.read_address_format("JP")
		self.assertEqual(jp_spec["fields"], ["postal_code", "region", "line1", "line2"])
		self.assertEqual(jp_spec["required"], ["postal_code", "region", "line1"])

		valid_jp = {
			"party": {"kind": "company", "name": "Example KK", "tax_id": None},
			"billing_address": {
				"billing_country": "JP",
				"postal_code": "100-0001",
				"region": "Tokyo",
				"line1": "Chiyoda 1-1",
			},
		}
		sandbox.save_billing_draft(valid_jp)
		self.assertEqual(len(sandbox.db.inserted_docs), 1)

		invalid_jp = {
			**valid_jp,
			"billing_address": {**valid_jp["billing_address"], "postal_code": "1000001"},
		}
		with self.assertRaises(sandbox.billing_identity.BillingIdentityError):
			sandbox.save_billing_draft(invalid_jp)

		mismatched_tr = {
			"party": {"kind": "company", "name": "Örnek AŞ", "tax_id": None},
			"billing_address": {
				"billing_country": "TR",
				"line1": "Moda Caddesi 5",
				"district": "Çankaya",
				"province": "İstanbul",
				"postal_code": "34710",
			},
		}
		with self.assertRaises(sandbox.billing_identity.BillingIdentityError):
			sandbox.save_billing_draft(mismatched_tr)
		self.assertEqual(sandbox.response["billing_errors"][0]["field"], "billing_address.district")

	def test_read_endpoint_returns_registered_genui_base_components_and_checks_access(self) -> None:
		sandbox = CCP265Sandbox("cc-p265-e.test", "org-cc-p265-e", "billing@cc-p265-e.test")
		form_spec = sandbox.read_address_format("DE")
		self.assertEqual(
			form_spec["components"],
			[
				{"field": "line1", "editable": True, "mode": "manual", "type": "field"},
				{"field": "line2", "editable": True, "mode": "manual", "type": "field"},
				{"field": "postal_code", "editable": True, "mode": "manual", "type": "field"},
				{"field": "city", "editable": True, "mode": "manual", "type": "field"},
			],
		)

		guest_sandbox = CCP265Sandbox("cc-p265-e.test", "org-cc-p265-e", "Guest")
		with self.assertRaises(PermissionError):
			guest_sandbox.read_address_format("DE")

		foreign_sandbox = CCP265Sandbox(
			"cc-p265-e.test", "org-cc-p265-e", "outsider@other.test", member=False
		)
		with self.assertRaises(PermissionError):
			foreign_sandbox.read_address_format("DE")

	def test_validator_and_read_service_accept_constructor_injected_collaborators(self) -> None:
		billing_identity, _site_membership, _billing_api = _load_modules()
		repository = billing_identity.ContractAddressFormatRepository(
			{
				"DE": {
					"fields": ["line1", "postal_code", "city"],
					"required": ["line1", "postal_code", "city"],
					"postal_code_pattern": "^[0-9]{5}$",
				},
				"default": {
					"fields": ["line1", "city"],
					"required": ["line1", "city"],
					"postal_code_pattern": None,
				},
			}
		)
		validator = billing_identity.BillingAddressValidator(format_repository=repository)
		problems = validator.validate_address(
			{"billing_country": "DE", "line1": "Hauptstrasse 1", "postal_code": "1234", "city": "Bonn"}
		)
		self.assertEqual([(entry["field"], entry["code"]) for entry in problems], [("billing_address.postal_code", "invalid")])


if __name__ == "__main__":
	unittest.main()
