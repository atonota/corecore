# SPDX-License-Identifier: MIT
"""Endpoint permission tests for `platform_core.api.invoices.download_invoice` (CC-40)."""

from __future__ import annotations

import importlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

PACKAGE = Path(__file__).resolve().parents[1]


def _has_real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()


class _PermissionError(PermissionError):
	http_status_code = 403


class _ValidationError(ValueError):
	http_status_code = 400


def _module(name: str, **attributes: object) -> types.ModuleType:
	created = types.ModuleType(name)
	created.__dict__.update(attributes)
	return created


def _stand_ins() -> dict[str, types.ModuleType]:
	def decorator(*_args: object, **_kwargs: object):
		return lambda function: function

	def throw(message: str, exc: type[BaseException] = _ValidationError) -> None:
		raise exc(message)

	frappe_module = _module(
		"frappe",
		whitelist=decorator,
		_=lambda text, context=None: text,
		throw=throw,
		PermissionError=_PermissionError,
		ValidationError=_ValidationError,
		conf={},
		form_dict={},
		session=SimpleNamespace(user="Guest"),
		local=SimpleNamespace(site="alpha.example.test", response={}, response_headers={}),
		db=SimpleNamespace(exists=lambda *_args, **_kwargs: None),
		get_roles=lambda _user=None: [],
		has_permission=lambda *_args, **_kwargs: False,
	)
	api_package = _module("platform_core.api")
	api_package.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe_module,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
		"platform_core.api": api_package,
		"requests": _module(
			"requests",
			post=Mock(side_effect=AssertionError("Unexpected network call")),
			RequestException=OSError,
		),
	}


def _load_modules():
	names = (
		"platform_core.invoice_export",
		"platform_core.identity.site_membership",
		"platform_core.api.invoices",
	)
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in names)
	with patch.dict(sys.modules, _stand_ins()):
		return tuple(importlib.import_module(name) for name in names)


class InvoiceEndpointAccessTests(unittest.TestCase):
	def setUp(self) -> None:
		self.invoice_export, self.site_membership, self.invoices_api = _load_modules()
		self.foreign_invoice = {
			"company": "org-foreign",
			"site": "foreign.example.test",
			"billing_period": "2026-12",
			"invoice_number": "INV-FOREIGN-01",
			"issued_on": "2026-12-01",
			"currency": "TRY",
			"lines": [
				{
					"line_id": "1",
					"description": "Foreign Subscription",
					"net": {"value": "100.00", "currency": "TRY"},
					"tax_rate": "20",
					"tax": {"value": "20.00", "currency": "TRY"},
					"gross": {"value": "120.00", "currency": "TRY"},
					"tax_status": "calculated",
					"reason_code": "TAX_STANDARD_RATE",
				}
			],
			"totals": {
				"net": {"value": "100.00", "currency": "TRY"},
				"tax": {"value": "20.00", "currency": "TRY"},
				"gross": {"value": "120.00", "currency": "TRY"},
			},
		}
		self.repository = self.invoice_export.InMemoryInvoiceRepository([self.foreign_invoice])

	@staticmethod
	def _raise_error(message: str, exc: type[BaseException] = _ValidationError) -> None:
		raise exc(message)

	def _fake_frappe(self, caller: str, response: dict[str, object]) -> SimpleNamespace:
		return SimpleNamespace(
			conf={"keycloak_organization_id": "org-own"},
			form_dict={},
			session=SimpleNamespace(user=caller),
			local=SimpleNamespace(site="own.example.test", response=response, response_headers={}),
			db=SimpleNamespace(
				exists=lambda doctype, filters=None: (
					"membership-own"
					if doctype == self.site_membership.MEMBERSHIP_DOCTYPE
					and isinstance(filters, dict)
					and filters.get("user") == "admin@own.example.test"
					and filters.get("organization") == "org-own"
					and filters.get("status") == "active"
					else None
				)
			),
			get_roles=lambda user=None: (
				["Tenant Admin"] if (user or caller) == "admin@own.example.test" else []
			),
			has_permission=lambda doctype, ptype="read", doc=None, user=None, **_kw: (
				doctype == "User" and ptype == "read" and doc == user and user == "admin@own.example.test"
			),
			_=lambda text, context=None: text,
			throw=self._raise_error,
			PermissionError=_PermissionError,
			ValidationError=_ValidationError,
		)

	def test_download_invoice_guest_denied(self) -> None:
		response: dict[str, object] = {}
		fake_frappe = self._fake_frappe("Guest", response)
		service = self.invoices_api.invoice_download_service(repository=self.repository)
		with (
			patch.object(self.site_membership, "frappe", fake_frappe),
			patch.object(self.invoices_api, "frappe", fake_frappe),
			patch.object(self.invoices_api, "invoice_download_service", return_value=service),
			self.assertRaises(_PermissionError),
		):
			self.invoices_api.download_invoice(invoice_number="INV-FOREIGN-01")
		self.assertEqual(response, {})

	def test_download_invoice_foreign_data_denied(self) -> None:
		response: dict[str, object] = {}
		fake_frappe = self._fake_frappe("admin@own.example.test", response)
		service = self.invoices_api.invoice_download_service(repository=self.repository)
		with (
			patch.object(self.site_membership, "frappe", fake_frappe),
			patch.object(self.invoices_api, "frappe", fake_frappe),
			patch.object(self.invoices_api, "invoice_download_service", return_value=service),
			self.assertRaises(_PermissionError) as denied,
		):
			self.invoices_api.download_invoice(invoice_number="INV-FOREIGN-01")
		self.assertEqual(response, {})
		self.assertNotIn("org-foreign", str(denied.exception))
		self.assertNotIn("120.00", str(denied.exception))


if __name__ == "__main__":
	unittest.main()
