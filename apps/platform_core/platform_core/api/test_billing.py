# SPDX-License-Identifier: MIT
"""Endpoint permission tests for `platform_core.api.billing.get_address_format` (CC-P265)."""

from __future__ import annotations

import importlib
import importlib.util
import sys
import types
import unittest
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


class _PermissionError(PermissionError):
	http_status_code = 403


class _ValidationError(ValueError):
	http_status_code = 417


def _module(name: str, **attributes: object) -> types.ModuleType:
	created = types.ModuleType(name)
	created.__dict__.update(attributes)
	return created


def _stand_ins() -> dict[str, types.ModuleType]:
	def decorator(*_args: object, **_kwargs: object):
		return lambda function: function

	def throw(message: str, exc: type[BaseException] = _ValidationError) -> None:
		raise exc(message)

	frappe_utils = _module("frappe.utils", now_datetime=lambda: None)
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
		local=SimpleNamespace(site="own.example.test", response={}),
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


class BillingAddressFormatEndpointAccessTests(unittest.TestCase):
	def setUp(self) -> None:
		self.billing_identity, self.site_membership, self.billing_api = _load_modules()

	@staticmethod
	def _raise_error(message: str, exc: type[BaseException] = _ValidationError) -> None:
		raise exc(message)

	def _fake_frappe(
		self,
		caller: str,
		response: dict[str, object],
		*,
		form_dict: dict[str, object] | None = None,
	) -> SimpleNamespace:
		return SimpleNamespace(
			conf={"keycloak_organization_id": "org-own"},
			form_dict=dict(form_dict or {"billing_country": "DE"}),
			session=SimpleNamespace(user=caller),
			local=SimpleNamespace(site="own.example.test", response=response),
			db=SimpleNamespace(
				exists=lambda doctype, filters=None: (
					"membership-own"
					if doctype == self.site_membership.MEMBERSHIP_DOCTYPE
					and isinstance(filters, dict)
					and filters.get("user") == "member@own.example.test"
					and filters.get("organization") == "org-own"
					and filters.get("status") == "active"
					else None
				)
			),
			has_permission=lambda doctype, ptype="read", doc=None, user=None, **_kw: (
				doctype == "User"
				and ptype == "read"
				and doc == user
				and user in {"member@own.example.test", "member@foreign.example.test"}
			),
			_=lambda text, context=None: text,
			throw=self._raise_error,
			PermissionError=_PermissionError,
			ValidationError=_ValidationError,
		)

	def test_get_address_format_guest_denied(self) -> None:
		response: dict[str, object] = {}
		fake_frappe = self._fake_frappe("Guest", response)
		with (
			patch.object(self.billing_identity, "frappe", fake_frappe),
			patch.object(self.site_membership, "frappe", fake_frappe),
			patch.object(self.billing_api, "frappe", fake_frappe),
			self.assertRaises(_PermissionError),
		):
			self.billing_api.get_address_format(billing_country="DE")
		self.assertEqual(response, {})

	def test_get_address_format_foreign_data_denied(self) -> None:
		response: dict[str, object] = {}
		fake_frappe = self._fake_frappe("member@foreign.example.test", response)
		with (
			patch.object(self.billing_identity, "frappe", fake_frappe),
			patch.object(self.site_membership, "frappe", fake_frappe),
			patch.object(self.billing_api, "frappe", fake_frappe),
			self.assertRaises(_PermissionError),
		):
			self.billing_api.get_address_format(billing_country="DE")
		self.assertEqual(response, {})

		foreign_query_frappe = self._fake_frappe(
			"member@own.example.test",
			response,
			form_dict={"billing_country": "DE", "company": "org-foreign"},
		)
		with (
			patch.object(self.billing_identity, "frappe", foreign_query_frappe),
			patch.object(self.site_membership, "frappe", foreign_query_frappe),
			patch.object(self.billing_api, "frappe", foreign_query_frappe),
			self.assertRaises(_ValidationError),
		):
			self.billing_api.get_address_format(billing_country="DE")


if __name__ == "__main__":
	unittest.main()
