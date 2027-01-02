# SPDX-License-Identifier: MIT
"""MOD-05 (CC-P466): a module runs without its optional capability.

Expected behaviour comes from task CC-P466:

- MOD-05-A: without the CRM provider the accounting module opens, its basic action runs and its
  manifest lists its own screens. The CRM link is hidden and nothing is refused.
- MOD-05-B: once the CRM provider is open on a site, only the CRM link of the accounting module
  appears. Another company without CRM still sees no link. An unauthorized role is refused.

A screen of `app_module_screens` names its optional capability as `{action: version range}`. The
manifest asks `platform_core.sdk.capabilities.provider_for`, the only provider selector.
The accounting module is the MOD-01 sample app. The CRM app `mod_05_crm` is a fake provider that
only declares `sdk_modules`. Each company site is an isolated stand-in named `*.mod05.example.test`.
"""

import unittest

from platform_core.tests.test_mod_01 import SAMPLE_APP, SAMPLE_ROLE, BASE_FRAPPE, Mod01CompanySite

CRM_APP = "mod_05_crm"
CRM_RANGE = ">=1.0.0,<2.0.0"
LEDGER = {"id": "ledger", "title": "Ledger"}
CRM_LINK = {"id": "crm_contacts", "title": "CRM contacts", "capability": {"crm_contacts": CRM_RANGE}}


class Mod05Site(Mod01CompanySite):
	"""One company site with the accounting module and, when installed, the fake CRM app."""

	def __init__(self, name: str, crm: bool, screens=(LEDGER, CRM_LINK)) -> None:
		organization = f"org-{name.split('.')[0]}"
		apps = ("frappe", "platform_core", SAMPLE_APP, *((CRM_APP,) if crm else ()))
		super().__init__(name, organization, [{"id": f"{name}-1", "company": organization}], installed_apps=apps)
		self.config["sdk_enabled_apps"] = [SAMPLE_APP, *((CRM_APP,) if crm else ())]
		self.closed = []
		self.screens = [dict(screen) for screen in screens]

	def _hooks(self, hook_name: str, app_name: str | None = None):
		if app_name == SAMPLE_APP and hook_name == "app_module_screens":
			return self.screens
		if app_name == CRM_APP and hook_name == "sdk_modules":
			return [{"name": "contacts", "version": "1.1.0", "actions": ["crm_contacts"]}]
		return super()._hooks(hook_name, app_name)

	def accounting(self) -> dict:
		return next(entry for entry in self.manifest()["apps"] if entry["name"] == SAMPLE_APP)


class TestModuleRunsWithoutOptionalCapability(unittest.TestCase):
	"""MOD-05-A."""

	def test_mod_05_a_accounting_opens_without_crm_and_hides_only_the_crm_link(self):
		site = Mod05Site("alpha.mod05.example.test", crm=False)

		self.assertEqual(site.set_state(True), {"module": SAMPLE_APP, "enabled": True})
		accounting = site.accounting()
		self.assertEqual(accounting["screens"], [LEDGER])
		self.assertNotIn("rejected_screens", accounting)
		expected = [{"id": "alpha.mod05.example.test-1", "company": "org-alpha"}]
		self.assertEqual(site.call_sdk(), expected)
		self.assertEqual(site.call_app(), expected)

	def test_mod_05_a_invalid_optional_capability_is_refused_with_a_reason(self):
		broken = {"id": "crm_broken", "title": "CRM broken", "capability": {"crm_contacts": "1.0"}}
		site = Mod05Site("gamma.mod05.example.test", crm=True, screens=(LEDGER, broken))
		accounting = site.accounting()
		self.assertEqual(accounting["screens"], [LEDGER])
		self.assertEqual(accounting["rejected_screens"], [{"id": "crm_broken", "reason": "invalid_capability"}])


class TestOptionalCapabilityShowsOnlyItsLink(unittest.TestCase):
	"""MOD-05-B."""

	def test_mod_05_b_crm_shows_only_its_link_on_its_own_company(self):
		alpha = Mod05Site("alpha.mod05.example.test", crm=False)
		beta = Mod05Site("beta.mod05.example.test", crm=True)

		self.assertEqual(beta.accounting()["screens"], [LEDGER, {"id": "crm_contacts", "title": "CRM contacts"}])
		self.assertEqual(beta.call_sdk(), [{"id": "beta.mod05.example.test-1", "company": "org-beta"}])
		self.assertEqual(alpha.accounting()["screens"], [LEDGER])
		# The CRM app is a provider only. It declares no screen of its own.
		crm = next(entry for entry in beta.manifest()["apps"] if entry["name"] == CRM_APP)
		self.assertEqual(crm["screens"], [])

	def test_mod_05_b_unauthorized_role_and_missing_membership_are_refused(self):
		site = Mod05Site("delta.mod05.example.test", crm=True)
		site.roles = ["Desk User"]
		with self.assertRaises(BASE_FRAPPE.PermissionError):
			site.call_sdk()
		site.user = "outsider@other.mod05.example.test"
		with self.assertRaises(BASE_FRAPPE.PermissionError):
			site.manifest()
		self.assertNotIn(SAMPLE_ROLE, site.roles)


if __name__ == "__main__":
	unittest.main()
