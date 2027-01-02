# SPDX-License-Identifier: MIT
"""MOD-06 (CC-P467): a dependency cycle between required module capabilities is refused.

Expected behaviour comes from task CC-P467:

- MOD-06-A: when module A requires a capability of B and B requires a capability of A, opening
  either module is refused. The response explains the cycle. The site config is not written.
- MOD-06-B: a one-way requirement opens. A Frappe `required_apps` install requirement and an
  optional capability without a provider do not count as a cycle. An unauthorized role is refused
  before any manifest is read.

The tests call the product entry point `platform_core.api.app_modules.set_module_state` through
the MOD-04 stand-in site. Each company site is isolated and named `*.mod06.example.test`. The apps
`mod_06_*` are fake manifests and never call the network.
"""

import unittest

from platform_core.tests.test_mod_01 import BASE_FRAPPE
from platform_core.tests.test_mod_04 import Mod04Site, ModuleCapabilityError

LEDGER = "mod_06_ledger"
APPROVAL = "mod_06_approval"
AUDIT = "mod_06_audit"
RANGE = ">=1.0.0,<2.0.0"
APPS = (LEDGER, APPROVAL, AUDIT)


def _app(version: str, actions, requires=None, required_apps=()) -> dict:
	manifest = {"sdk_modules": [{"name": "main", "version": version, "actions": list(actions)}]}
	if requires:
		manifest["app_module_required_capabilities"] = {action: [RANGE] for action in requires}
	if required_apps:
		manifest["required_apps"] = list(required_apps)
	return manifest


# Ledger needs approval, approval needs ledger posting.
MUTUAL = {
	LEDGER: _app("1.0.0", ["post_entry"], requires=["approve_entry"]),
	APPROVAL: _app("1.0.0", ["approve_entry"], requires=["post_entry"]),
}
# Ledger needs approval. Approval needs nothing and names ledger only as an install requirement.
ONE_WAY = {
	LEDGER: _app("1.0.0", ["post_entry"], requires=["approve_entry"], required_apps=[APPROVAL]),
	APPROVAL: _app("1.0.0", ["approve_entry"], required_apps=[LEDGER]),
}


def _site(name: str, hooks: dict, closed=APPS, roles=("System Manager",)) -> Mod04Site:
	return Mod04Site(name, enabled_apps=APPS, roles=roles, hooks=hooks, closed=closed)


class TestCapabilityCycleIsRefused(unittest.TestCase):
	"""MOD-06-A."""

	def test_mod_06_a_mutual_requirement_is_refused_and_explained(self):
		alpha = _site("alpha.mod06.example.test", MUTUAL)
		with self.assertRaises(ModuleCapabilityError) as refused:
			alpha.open(LEDGER)

		self.assertEqual(refused.exception.http_status_code, 422)
		self.assertEqual(alpha.response["module_capability_error"], {
			"code": "ModuleCapabilityError",
			"module": LEDGER,
			"missing": [],
			"cycle": [LEDGER, APPROVAL, LEDGER],
			"details": [
				{"module": LEDGER, "capability": "approve_entry", "provider": APPROVAL, "reason": "dependency_cycle"},
				{"module": APPROVAL, "capability": "post_entry", "provider": LEDGER, "reason": "dependency_cycle"},
			],
		})
		self.assertEqual(alpha.writes, [])
		self.assertIn(LEDGER, alpha.config["closed_app_modules"])

		# An open partner does not hide the cycle.
		partner_open = _site("alpha-open.mod06.example.test", MUTUAL, closed=(LEDGER,))
		with self.assertRaises(ModuleCapabilityError):
			partner_open.open(LEDGER)
		self.assertEqual(partner_open.response["module_capability_error"]["cycle"], [LEDGER, APPROVAL, LEDGER])
		self.assertEqual(partner_open.writes, [])

		# Another company with the one-way manifest opens the same module. Alpha stays closed.
		beta = _site("beta.mod06.example.test", ONE_WAY, closed=(LEDGER,))
		self.assertEqual(beta.open(LEDGER), {"module": LEDGER, "enabled": True})
		self.assertIn(LEDGER, alpha.config["closed_app_modules"])

	def test_mod_06_a_indirect_cycle_names_every_module(self):
		hooks = {
			LEDGER: _app("1.0.0", ["post_entry"], requires=["approve_entry"]),
			APPROVAL: _app("1.0.0", ["approve_entry"], requires=["audit_entry"]),
			AUDIT: _app("1.0.0", ["audit_entry"], requires=["post_entry"]),
		}
		site = _site("gamma.mod06.example.test", hooks, closed=(APPROVAL,))
		with self.assertRaises(ModuleCapabilityError):
			site.open(APPROVAL)
		self.assertEqual(site.response["module_capability_error"]["cycle"], [APPROVAL, AUDIT, LEDGER, APPROVAL])


class TestOneWayRequirementOpens(unittest.TestCase):
	"""MOD-06-B."""

	def test_mod_06_b_one_way_requirement_and_install_requirement_open(self):
		site = _site("alpha-one-way.mod06.example.test", ONE_WAY, closed=(LEDGER, APPROVAL))
		# The provider has no required capability and opens first.
		self.assertEqual(site.open(APPROVAL), {"module": APPROVAL, "enabled": True})
		self.assertEqual(site.open(LEDGER), {"module": LEDGER, "enabled": True})
		self.assertNotIn("module_capability_error", site.response)

		# A provider outside the version range makes no cycle. The missing provider is reported.
		hooks = {**MUTUAL, APPROVAL: _app("2.0.0", ["approve_entry"], requires=["post_entry"])}
		other = _site("beta-range.mod06.example.test", hooks)
		with self.assertRaises(ModuleCapabilityError):
			other.open(LEDGER)
		self.assertNotIn("cycle", other.response["module_capability_error"])
		self.assertEqual(other.response["module_capability_error"]["missing"], ["approve_entry"])

		# An optional capability is not declared, so its absent provider blocks nothing.
		optional = _site("gamma-optional.mod06.example.test", {AUDIT: _app("1.0.0", ["audit_entry"])})
		self.assertEqual(optional.open(AUDIT), {"module": AUDIT, "enabled": True})

	def test_mod_06_b_unauthorized_role_is_refused_before_manifest_is_read(self):
		site = _site("beta-viewer.mod06.example.test", MUTUAL, roles=("Desk User",))
		with self.assertRaises(BASE_FRAPPE.PermissionError):
			site.open(LEDGER)
		self.assertEqual(site.hooks_read, [])
		self.assertEqual(site.writes, [])


if __name__ == "__main__":
	unittest.main()
