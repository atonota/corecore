# SPDX-License-Identifier: MIT
"""CC-P714: a Builder Component binds permitted Corecore data through the `builder_page_data` hook.

Frappe Builder (f691d236) calls each `builder_page_data` function of each installed App with the
Builder Page and keeps the result under the App name (`BuilderPage.get_app_page_data`). The test calls
the functions listed in `platform_core/hooks.py` the same way. Builder itself is not installed here.

- Acceptance A: the list repeater and the detail page of one component read the same mapped product data.
  A design update of the component keeps the source field mapping.
- Acceptance B: draft or private records and the sources of a closed module reach no public page. An
  unpublished page gets data only for an editor. Two isolated companies, an editor and a role without rights.
"""

from __future__ import annotations

import copy
import importlib
import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.tests.test_public_01 import ALPHA_BILLING, ALPHA_EDITOR, Public01Case

PRODUCTS = {
	"alpha": [
		{"item_code": "ALP-1", "item_name": "Alpha Router", "standard_rate": 120.5, "published": 1,
		 "website_image": "/files/alpha-router.png", "supplier_cost": 55},
		{"item_code": "ALP-2", "item_name": "Alpha Draft Switch", "standard_rate": 80, "published": 0},
		{"item_code": "ALP-3", "item_name": "Alpha Private Kit", "standard_rate": 9, "published": 1, "is_private": 1},
	],
	"beta": [{"item_code": "BET-1", "item_name": "Beta Sensor", "standard_rate": 15, "published": 1}],
}


class FakeProductSource:
	"""Stand-in for an ERP App source. It reads only records of the active company site."""

	source_key = "erp_products"
	builder_fields = {"code": "item_code", "title": "item_name", "price": "standard_rate", "image": "website_image"}
	builder_key = "code"

	def __init__(self, site_gateway) -> None:
		self.site = site_gateway

	def builder_records(self):
		return copy.deepcopy(PRODUCTS[self.site.active_site.site_name.split(".")[0]])


def erp_products_source() -> FakeProductSource:
	return FakeProductSource(_HARNESS[0])


_HARNESS: list[object] = []

CARD = {
	"blockId": "product-card",
	"baseStyles": {"padding": "8px"},
	"children": [
		{"blockId": "title", "dataKey": {"key": "title", "property": "innerHTML", "type": "key"}},
		{"blockId": "price", "dataKey": {"key": "price", "property": "innerHTML", "type": "key"}},
	],
}


def bound_values(component: dict, record: dict) -> dict[str, object]:
	"""Resolve the component's `dataKey` bindings against one record, as Builder renders them."""
	return {child["blockId"]: record.get(child["dataKey"]["key"]) for child in component["children"]}


class CcP714BuilderDataCase(unittest.TestCase):
	def setUp(self) -> None:
		Public01Case.setUp(self)
		_HARNESS[:] = [self.harness]
		self.installed_apps = ["frappe", "platform_core", "erpnext"]
		self.closed_apps: list[str] = []
		sys.modules["frappe"].get_installed_apps = lambda *_a, **_k: list(self.installed_apps)
		self.harness.custom_hooks[("erpnext", "public_page_providers")] = {
			"erp_products": [f"{__name__}.erp_products_source"]
		}
		for mod_name in ("platform_core.shell.public_sources", "platform_core.shell.builder_data"):
			sys.modules.pop(mod_name, None)
		hooks = importlib.import_module("platform_core.hooks")
		self.hook_paths = list(hooks.builder_page_data)

	def _page_data(self, company_site, *, published=1, user="Guest", sid="Guest", query=None) -> dict:
		"""Call the hook like `BuilderPage.get_app_page_data` and return the `platform_core` part."""
		self.harness.activate(company_site, user=user, sid=sid, path="/products", query=query)
		self.harness.conf["closed_app_modules"] = list(self.closed_apps)
		page = SimpleNamespace(name="BP-PRODUCTS", published=published)
		app_data: dict[str, dict] = {}
		for dotted_path in self.hook_paths:
			if hook_data := self.harness.get_attr(dotted_path)(page):
				app_data.setdefault("platform_core", {}).update(hook_data)
		return app_data.get("platform_core", {})

	def test_cc_p714_a_list_and_detail_share_mapped_data_after_design_update(self) -> None:
		listing = self._page_data(self.harness.alpha)["erp_products"]
		detail = self._page_data(self.harness.alpha, query={"code": "ALP-1"})["erp_products"]
		expected = {"code": "ALP-1", "title": "Alpha Router", "price": 120.5, "image": "/files/alpha-router.png"}
		self.assertEqual(listing["items"], [expected])
		self.assertIsNone(listing["item"])
		self.assertEqual(detail["item"], expected)
		self.assertNotIn("supplier_cost", json.dumps(detail))

		redesigned = copy.deepcopy(CARD)
		redesigned["baseStyles"] = {"padding": "24px", "display": "grid"}
		redesigned["children"].reverse()
		for component in (CARD, redesigned):
			self.assertEqual(bound_values(component, listing["items"][0]), bound_values(component, detail["item"]))
			self.assertEqual(bound_values(component, detail["item"]), {"title": "Alpha Router", "price": 120.5})

		beta = self._page_data(self.harness.beta, query={"code": "ALP-1"})["erp_products"]
		self.assertEqual([product["code"] for product in beta["items"]], ["BET-1"])
		self.assertIsNone(beta["item"])

	def test_editor_without_write_access_to_this_draft_receives_no_data(self) -> None:
		def can_edit_other_pages(doctype, ptype="read", doc=None, user=None):
			return (
				doctype == "Builder Page" and ptype == "write" and user == ALPHA_EDITOR
				and getattr(doc, "name", None) != "BP-PRODUCTS"
			)

		self.harness.alpha.has_permission = can_edit_other_pages
		self.assertEqual(
			self._page_data(self.harness.alpha, published=0, user=ALPHA_EDITOR, sid=self.alpha_editor_sid), {}
		)

	def test_guest_visibility_dates_and_company_apply_to_list_and_detail(self) -> None:
		for rule in ({"visibility": "private"}, {"allow_guest": 0}, {"docstatus": 2},
				{"organization": "other"}, {"start_date": "2099-01-01"}, {"end_date": "2000-01-01"}):
			with self.subTest(rule=rule), patch.dict(PRODUCTS["alpha"][0], rule):
				out = self._page_data(self.harness.alpha, query={"code": "ALP-1"})
				self.assertEqual(out["erp_products"], {"items": [], "item": None})

	def test_hidden_source_fields_cannot_be_renamed_into_public_fields(self) -> None:
		self.harness.alpha.metas["Catalog"] = (
			SimpleNamespace(fieldname="internal", fieldtype="Password", permlevel=0),
			SimpleNamespace(fieldname="margin", fieldtype="Currency", permlevel=1),
			SimpleNamespace(fieldname="contact", fieldtype="Data", permlevel=0, mask=1),
		)
		with (
			patch.object(FakeProductSource, "doctype", "Catalog", create=True),
			patch.dict(FakeProductSource.builder_fields, {
				"label": "api_secret", "info": "internal", "net": "margin", "detail": "contact",
			}),
			patch.dict(PRODUCTS["alpha"][0], {
				"api_secret": "hidden", "internal": "hidden", "margin": 99, "contact": "hidden",
			}),
		):
			products = self._page_data(self.harness.alpha, query={"code": "ALP-1"})["erp_products"]
			for product in (products["items"][0], products["item"]):
				self.assertEqual(product["code"], "ALP-1")
				self.assertFalse({"label", "info", "net", "detail"}.intersection(product))

	def test_disabled_provider_is_not_read(self) -> None:
		with (
			patch.object(FakeProductSource, "is_installed", return_value=False, create=True),
			patch.object(FakeProductSource, "builder_records", return_value=[]) as read_records,
		):
			self.assertEqual(self._page_data(self.harness.alpha), {})
			read_records.assert_not_called()

	def test_denied_subscription_does_not_load_the_provider(self) -> None:
		with (
			patch("platform_core.subscription.module_endpoints_open", return_value=False),
			patch(f"{__name__}.erp_products_source", wraps=erp_products_source) as factory,
		):
			self.assertEqual(self._page_data(self.harness.alpha), {})
			factory.assert_not_called()

	def test_cc_p714_b_draft_private_closed_module_and_unpublished_page_export_nothing(self) -> None:
		for code in ("ALP-2", "ALP-3"):
			hidden = self._page_data(self.harness.alpha, query={"code": code})["erp_products"]
			self.assertEqual([product["code"] for product in hidden["items"]], ["ALP-1"])
			self.assertIsNone(hidden["item"])

		self.assertEqual(self._page_data(self.harness.alpha, published=0), {})
		self.assertEqual(
			self._page_data(self.harness.alpha, published=0, user=ALPHA_BILLING, sid=self.alpha_billing_sid), {}
		)
		self.harness.alpha.has_permission = lambda doctype, ptype="read", doc=None, user=None: (
			doctype == "Builder Page" and ptype == "write" and user == ALPHA_EDITOR
			and getattr(doc, "name", None) == "BP-PRODUCTS"
		)
		editor_view = self._page_data(self.harness.alpha, published=0, user=ALPHA_EDITOR, sid=self.alpha_editor_sid)
		self.assertEqual([product["code"] for product in editor_view["erp_products"]["items"]], ["ALP-1"])

		self.closed_apps = ["erpnext"]
		self.assertEqual(self._page_data(self.harness.alpha), {})
		self.closed_apps = []
		self.installed_apps = ["frappe", "platform_core"]
		self.assertEqual(self._page_data(self.harness.beta), {})


if __name__ == "__main__":
	unittest.main()
