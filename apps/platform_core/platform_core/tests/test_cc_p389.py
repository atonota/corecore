# SPDX-License-Identifier: MIT
"""CC-P389: a submitted Sales Order marks its linked CRM Deal as won.

Expected behaviour comes from task CC-P389:

- CC-P389-A: a Quotation opened from a Deal becomes a Sales Order that is submitted. The Deal is won.
- CC-P389-B: a Sales Order that is not linked to a Deal is submitted. No Deal changes.
- CC-P389-C: the Quotation is cancelled. The Deal does not show as won.

Frappe CRM 16.11 (branch version-16) already closes the Deal in
`crm.integrations.erpnext.deal_outcomes`, but only when "ERPNext CRM Settings" has
`close_deals_from_erpnext` with a Won stage, a Lost stage and a loss reason. The bridge fills
that setting from its install and migrate hooks. The test runs those hooks as Frappe does and
represents the CRM rule with `CrmStandIn`, which follows the CRM code of that version.

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p389 -v)
"""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

BRIDGE_APP = Path(__file__).resolve().parents[4] / "apps" / "erpnext_bridge"
if str(BRIDGE_APP) not in sys.path:
	sys.path.insert(0, str(BRIDGE_APP))

SETTINGS = "ERPNext CRM Settings"
# Deal stages and loss reasons that Frappe CRM installs (crm/install.py).
DEAL_STAGES = [("Qualification", "Open", 1), ("Negotiation", "Ongoing", 4), ("Won", "Won", 6), ("Lost", "Lost", 7)]
LOSS_REASONS = ["No Decision-Maker", "Other", "Poor Fit"]


class TrialSite:
	"""The `cc-p389` trial site with ERPNext and Frappe CRM. Only the API the bridge uses."""

	def __init__(self, apps=("frappe", "erpnext", "crm", "platform_core", "erpnext_bridge")):
		self.apps = list(apps)
		self.defaults: dict[str, str] = {}
		self.settings = types.SimpleNamespace(
			enabled=0, is_erpnext_in_different_site=0, close_deals_from_erpnext=0,
			won_deal_status=None, lost_deal_status=None, default_deal_loss_reason=None, saves=0,
		)
		self.settings.update = lambda values: self.settings.__dict__.update(values)
		self.settings.save = lambda: setattr(self.settings, "saves", self.settings.saves + 1)
		self.deals = {"CRM-DEAL-0001": "Negotiation", "CRM-DEAL-0002": "Negotiation"}
		self.quotations: dict[str, dict] = {}

	def frappe_module(self) -> types.ModuleType:
		frappe = types.ModuleType("frappe")
		frappe.get_installed_apps = lambda: list(self.apps)
		frappe.get_meta = lambda doctype: types.SimpleNamespace(has_field=lambda field: hasattr(self.settings, field))
		frappe.get_single = lambda doctype: self.settings
		frappe.get_all = self.get_all
		frappe._ = lambda message, context=None: message
		frappe.log_error = lambda *args, **kwargs: None
		frappe.db = types.SimpleNamespace(
			get_default=self.defaults.get,
			set_default=self.defaults.__setitem__,
			exists=lambda doctype, name: doctype == "CRM Lost Reason" and name in LOSS_REASONS,
		)
		return frappe

	def get_all(self, doctype, filters=None, pluck=None, order_by=None, limit=None):
		if doctype == "CRM Deal Status":
			rows = sorted((stage for stage in DEAL_STAGES if stage[1] == filters["type"]), key=lambda row: row[2])
			return [row[0] for row in rows][:limit]
		return sorted(LOSS_REASONS)[:limit]

	def run_bridge_hooks(self, hook: str) -> None:
		"""Run the hook paths from `erpnext_bridge/hooks.py` the way Frappe resolves them."""
		with patch.dict(sys.modules, {"frappe": self.frappe_module()}):
			sys.modules.pop("erpnext_bridge.crm_deals", None)
			hooks = importlib.import_module("erpnext_bridge.hooks")
			paths = getattr(hooks, hook)
			for path in [paths] if isinstance(paths, str) else paths:
				module, function = path.rsplit(".", 1)
				getattr(importlib.import_module(module), function)()
			sys.modules.pop("erpnext_bridge.crm_deals", None)


class CrmStandIn:
	"""The ERPNext events of Frappe CRM 16.11 `deal_outcomes`, without the job queue."""

	def __init__(self, site: TrialSite):
		self.site = site

	def stage_type(self, stage):
		return {name: kind for name, kind, _position in DEAL_STAGES}.get(stage)

	def closure_on(self) -> bool:
		settings = self.site.settings
		return bool(settings.enabled and settings.close_deals_from_erpnext and not settings.is_erpnext_in_different_site)

	def sales_order_submitted(self, quotation_names: list[str]) -> None:
		deals = {self.site.quotations[name].get("crm_deal") for name in quotation_names} - {None}
		for deal in deals:
			if self.closure_on() and self.stage_type(self.site.deals[deal]) not in ("Won", "Lost"):
				self.site.deals[deal] = self.site.settings.won_deal_status

	def quotation_cancelled(self, name: str) -> None:
		# A cancel closes the Deal only as Lost, and only when a Lost Quotation is the last one left.
		quotation = self.site.quotations[name]
		quotation["docstatus"] = 2
		lost = [row for row in self.site.quotations.values() if row["crm_deal"] == quotation["crm_deal"]
			and row["docstatus"] == 1 and row["status"] == "Lost"]
		if self.closure_on() and lost:
			self.site.deals[quotation["crm_deal"]] = self.site.settings.lost_deal_status


class TestCcP389DealWonOnSalesOrder(unittest.TestCase):
	def migrated_site(self, **kwargs) -> tuple[TrialSite, CrmStandIn]:
		site = TrialSite(**kwargs)
		site.run_bridge_hooks("after_install")
		site.run_bridge_hooks("after_migrate")
		return site, CrmStandIn(site)

	def test_cc_p389_a_order_from_deal_quotation_marks_deal_won(self):
		site, crm = self.migrated_site()
		site.quotations["SAL-QTN-0001"] = {"crm_deal": "CRM-DEAL-0001", "docstatus": 1, "status": "Open"}

		crm.sales_order_submitted(["SAL-QTN-0001"])

		self.assertEqual(site.deals["CRM-DEAL-0001"], "Won")
		self.assertEqual(site.deals["CRM-DEAL-0002"], "Negotiation")
		self.assertEqual(
			(site.settings.won_deal_status, site.settings.lost_deal_status, site.settings.default_deal_loss_reason),
			("Won", "Lost", "Other"),
		)
		self.assertEqual(site.settings.saves, 1)

	def test_cc_p389_a_fails_without_the_bridge_setting(self):
		# Before CC-P389 the CRM rule stays off on a new site, so the Deal is not won.
		site = TrialSite()
		site.quotations["SAL-QTN-0001"] = {"crm_deal": "CRM-DEAL-0001", "docstatus": 1, "status": "Open"}

		CrmStandIn(site).sales_order_submitted(["SAL-QTN-0001"])

		self.assertEqual(site.deals["CRM-DEAL-0001"], "Negotiation")

	def test_cc_p389_b_order_without_deal_changes_no_deal(self):
		site, crm = self.migrated_site()
		site.quotations["SAL-QTN-0002"] = {"crm_deal": None, "docstatus": 1, "status": "Open"}

		crm.sales_order_submitted(["SAL-QTN-0002"])
		crm.sales_order_submitted([])

		self.assertEqual(site.deals, {"CRM-DEAL-0001": "Negotiation", "CRM-DEAL-0002": "Negotiation"})

	def test_cc_p389_c_cancelled_quotation_does_not_mark_deal_won(self):
		site, crm = self.migrated_site()
		site.quotations["SAL-QTN-0003"] = {"crm_deal": "CRM-DEAL-0001", "docstatus": 1, "status": "Open"}

		crm.quotation_cancelled("SAL-QTN-0003")

		self.assertNotEqual(crm.stage_type(site.deals["CRM-DEAL-0001"]), "Won")

	def test_site_choice_stays_after_a_later_migrate(self):
		site, _crm = self.migrated_site()
		site.settings.close_deals_from_erpnext = 0

		site.run_bridge_hooks("after_migrate")

		self.assertEqual(site.settings.close_deals_from_erpnext, 0)
		self.assertEqual(site.settings.saves, 1)

	def test_site_without_crm_or_with_remote_erpnext_is_not_changed(self):
		site, _crm = self.migrated_site(apps=("frappe", "erpnext", "platform_core", "erpnext_bridge"))
		self.assertEqual((site.settings.saves, site.defaults), (0, {}))

		remote = TrialSite()
		remote.settings.enabled = remote.settings.is_erpnext_in_different_site = 1
		remote.run_bridge_hooks("after_migrate")
		self.assertEqual((remote.settings.close_deals_from_erpnext, remote.settings.saves), (0, 0))


if __name__ == "__main__":
	unittest.main()
