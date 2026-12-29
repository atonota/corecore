# SPDX-License-Identifier: MIT
"""CC-166: the list export is bound to the plan's export capability.

The tests call `platform_core.api.collection.export_list`, the product entry point. The real
`collection` and `subscription` code runs. The Press subscription service, the Frappe cache and
the session are test doubles, so no site and no network are needed. The list file writer is a
double too: it already applies the record rules (G-70) and is tested on its own.

Each example has its own invented site, configuration, cache and Press reply. The examples share
no data. When Frappe is not installed, small stand-in modules supply only the imported names.
"""

import importlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

PACKAGE = Path(__file__).resolve().parents[1]


def _real_frappe() -> bool:
	# Another test may leave a stand-in module named "frappe". Only the installed package counts.
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return hasattr(loaded, "__path__")
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _real_frappe()
APP = "cc166_reports"
DOCTYPE = "CC166 Sales Report"
CAPABILITY = "report_export"


class PermissionDeniedError(Exception):
	http_status_code = 403


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Modules that need a Frappe bench or a third-party package."""

	def decorator(*_args, **_kwargs):
		return lambda function: function

	api = _module("platform_core.api")
	api.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": _module("frappe", whitelist=decorator, PermissionError=PermissionError, _=str),
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
		"requests": _module("requests", post=None, RequestException=OSError),
		"platform_core.api": api,
		"platform_core.shell.http": _module("platform_core.shell.http", no_store=None, require_session=None),
		"platform_core.shell.collection": _module(
			"platform_core.shell.collection",
			read_list=None,
			read_list_query=None,
			read_query=None,
			read_summary=None,
		),
		"platform_core.shell.list_export": _module(
			"platform_core.shell.list_export", export_list=None, read_query=None
		),
		"platform_core.shell.record_edit": _module("platform_core.shell.record_edit", save_record=None),
		"platform_core.shell.row_order": _module("platform_core.shell.row_order", reorder_rows=None),
	}


def _load():
	names = ("platform_core.api.collection", "platform_core.subscription", "platform_core.company_rate_limit")
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in names]
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return [importlib.import_module(name) for name in names]


collection_api, subscription, company_limit = _load()


class Tenant:
	"""One company's site: its own configuration, cache and Press plan."""

	def __init__(self, site: str, user: str, plan: str, plans: dict):
		self.user = user
		self.entries = {}
		key = uuid4().hex
		self.config = {
			"press_subscription_url": "https://press.example.test",
			f"sk_{APP}": key,
			"platform_subscriptions": {
				APP: {"enabled": True, "plans": plans, "exports": {DOCTYPE: CAPABILITY}},
			},
		}
		reply = {"site": site, "document_name": APP, "plan": plan, "enabled": 1}
		self.post = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: {"message": reply}))
		self.frappe = SimpleNamespace(
			conf=self.config,
			local=SimpleNamespace(site=site),
			cache=SimpleNamespace(
				get_value=lambda key, **options: self.entries.get(key),
				set_value=lambda key, snapshot, **options: self.entries.__setitem__(key, snapshot),
				delete_value=lambda key: self.entries.pop(key, None),
			),
			get_installed_apps=lambda **options: ["frappe", APP],
			PermissionError=PermissionDeniedError,
			_=lambda text, context=None: text,
		)
		self.write_export = Mock()

	def export(self, doctype: str = DOCTYPE):
		query = SimpleNamespace(doctype=doctype, fields=None, filters=None)
		with (
			patch.object(collection_api, "require_session", return_value=self.user),
			patch.object(company_limit, "enforce", lambda *_args, **_kwargs: None),
			patch.object(collection_api, "read_export_query", return_value=query),
			patch.object(collection_api, "write_export", self.write_export),
			patch.object(subscription, "frappe", self.frappe),
			patch.object(subscription, "requests", SimpleNamespace(post=self.post, RequestException=OSError)),
		):
			collection_api.export_list()
		return query


class TestCC166(unittest.TestCase):
	def test_cc_166_a_plan_with_export_right_starts_the_export(self):
		tenant = Tenant(
			"cc166-a.example.test",
			"cc166-a-reader@example.test",
			"pro",
			{"pro": {"features": ["overview", CAPABILITY]}},
		)
		query = tenant.export()
		tenant.write_export.assert_called_once_with(query, "cc166-a-reader@example.test")
		tenant.post.assert_called_once()

	def test_cc_166_b_company_without_the_right_is_refused(self):
		tenant = Tenant(
			"cc166-b.example.test",
			"cc166-b-reader@example.test",
			"basic",
			{"basic": {"features": ["overview"]}, "pro": {"features": [CAPABILITY]}},
		)
		with self.assertRaises(PermissionDeniedError) as refused:
			tenant.export()
		self.assertEqual(refused.exception.http_status_code, 403)
		tenant.write_export.assert_not_called()

	def test_capability_codes_are_exact_strings(self):
		# A text value is not a list of codes. "report_export" must not match "report_export_old".
		for features in ("report_export_old", [f"{CAPABILITY}_old"], [None, 1], {CAPABILITY: True}, None):
			with self.subTest(features=features):
				tenant = Tenant(
					"cc166-c.example.test",
					"cc166-c-reader@example.test",
					"pro",
					{"pro": {"features": features}},
				)
				with self.assertRaises(PermissionDeniedError):
					tenant.export()
				tenant.write_export.assert_not_called()

	def test_read_only_plan_with_the_right_still_exports(self):
		tenant = Tenant(
			"cc166-d.example.test",
			"cc166-d-reader@example.test",
			"archive",
			{"archive": {"features": [CAPABILITY], "read_only": True}},
		)
		tenant.export()
		tenant.write_export.assert_called_once()

	def test_unreachable_press_refuses_the_export(self):
		tenant = Tenant(
			"cc166-e.example.test",
			"cc166-e-reader@example.test",
			"pro",
			{"pro": {"features": [CAPABILITY]}},
		)
		tenant.post.side_effect = OSError("no route")
		with self.assertRaises(PermissionDeniedError):
			tenant.export()
		tenant.write_export.assert_not_called()

	def test_record_type_without_a_plan_rule_is_not_gated(self):
		tenant = Tenant(
			"cc166-f.example.test",
			"cc166-f-reader@example.test",
			"basic",
			{"basic": {"features": []}},
		)
		tenant.export("CC166 Free Note")
		tenant.write_export.assert_called_once()
		tenant.post.assert_not_called()


if __name__ == "__main__":
	unittest.main()
