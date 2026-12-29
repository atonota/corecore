# SPDX-License-Identifier: MIT
"""CC-P664: a capability provider is chosen from the module manifest of the installed apps.

Expected behaviour comes from task CC-P664:

- CC-P664-A: an installed and enabled provider is chosen on the existing Registry by its version
  and the action it offers. When two providers qualify, the company's site setting
  `sdk_providers` decides.
- CC-P664-B: when no provider can be chosen, the feature closes with a reason. No new registry
  store is used and the core needs no provider app.

The tests call the product entry point `platform_core.sdk.capabilities.provider_for`. It builds
`Registry.current()` from the `sdk_modules` hooks and reads the site config. Frappe is a local
stand-in that holds one company site. Each tenant builds its own stand-in, so tenants share no
state. The provider apps are fake and never call the network.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from platform_core.sdk import Extension, Module
from platform_core.sdk.capabilities import ProviderUnavailableError, provider_for

SIGN_RANGE = ">=1.2.0,<2.0.0"

MANIFESTS = {
	"acme_sign": [{"name": "signer", "version": "1.4.0", "actions": ["sign_document"],
		"module_class": "acme_sign.signer.Signer"}],
	"beta_sign": [{"name": "signer", "version": "1.2.3", "actions": ["sign_document", "verify"],
		"module_class": "beta_sign.signer.Signer"}],
	"old_sign": [{"name": "signer", "version": "1.1.9", "actions": ["sign_document"],
		"module_class": "old_sign.signer.Signer"}],
	"next_sign": [{"name": "signer", "version": "2.0.0", "actions": ["sign_document"],
		"module_class": "next_sign.signer.Signer"}],
	"notes": [{"name": "notes", "version": "1.0.0", "actions": ["list_notes"]}],
}


class Signer(Module):
	"""Fake provider class. Only a user with the signer role may sign."""

	actions = ("sign_document",)

	def permitted(self, action):
		return "Signer" in TENANT_ROLES.get("roles", ())

	def sign_document(self):
		return "signed"


TENANT_ROLES: dict = {}


def tenant(apps, settings=None):
	"""One company site: its installed and enabled apps and its own site config."""
	conf = {"sdk_enabled_apps": list(apps)}
	if settings is not None:
		conf["sdk_providers"] = settings
	return SimpleNamespace(
		conf=conf,
		get_installed_apps=lambda: ["frappe", "platform_core", *apps],
		get_hooks=Mock(side_effect=lambda hook, app_name=None: MANIFESTS.get(app_name, []) if hook == "sdk_modules" else []),
		get_attr=lambda path: Signer,
	)


def choose(site, action="sign_document", version=SIGN_RANGE):
	with patch.dict("sys.modules", {"frappe": site}):
		return provider_for(action, version)


class TestProviderChosenByVersionAndAction(unittest.TestCase):
	"""CC-P664-A."""

	def test_cc_p664_a_single_installed_provider_is_chosen_by_version_and_action(self):
		site = tenant(["acme_sign", "old_sign", "next_sign", "notes"])
		choice = choose(site)
		self.assertTrue(choice.available)
		self.assertIsNone(choice.reason)
		self.assertEqual(choice.provider, Extension("acme_sign", "signer", ("sign_document",), "1.4.0",
			"acme_sign.signer.Signer"))
		self.assertEqual(choice.module, "acme_sign.signer")
		site.get_hooks.assert_any_call("sdk_modules", app_name="acme_sign")

	def test_cc_p664_a_company_setting_decides_between_two_providers(self):
		tenant_a = tenant(["acme_sign", "beta_sign"], {"sign_document": "acme_sign.signer"})
		tenant_b = tenant(["acme_sign", "beta_sign"], {"sign_document": "beta_sign.signer"})
		self.assertEqual(choose(tenant_a).module, "acme_sign.signer")
		self.assertEqual(choose(tenant_b).module, "beta_sign.signer")
		self.assertEqual(choose(tenant_b, "verify").module, "beta_sign.signer")

	def test_cc_p664_a_choice_keeps_permission_check_of_the_registry(self):
		site = tenant(["acme_sign"])
		with patch.dict("sys.modules", {"frappe": site}):
			from platform_core.sdk import Registry

			choice = provider_for("sign_document", SIGN_RANGE)
			registry = Registry.current()
			TENANT_ROLES["roles"] = ("Signer",)
			self.addCleanup(TENANT_ROLES.clear)
			self.assertEqual(registry.check_permission(choice.module, "sign_document")(), "signed")
			TENANT_ROLES["roles"] = ("Guest",)
			with self.assertRaises(PermissionError):
				registry.check_permission(choice.module, "sign_document")


class TestFeatureClosesWithReason(unittest.TestCase):
	"""CC-P664-B."""

	def assert_closed(self, choice, reason):
		self.assertFalse(choice.available)
		self.assertIsNone(choice.provider)
		self.assertEqual(choice.reason, reason)
		with self.assertRaises(ProviderUnavailableError) as closed:
			choice.require()
		self.assertEqual(closed.exception.reason, reason)
		self.assertEqual(closed.exception.action, "sign_document")

	def test_cc_p664_b_feature_closes_with_reason_when_no_provider_qualifies(self):
		self.assert_closed(choose(tenant(["notes"])), "no_provider")
		self.assert_closed(choose(tenant(["old_sign", "next_sign"])), "no_compatible_version")
		self.assert_closed(choose(tenant(["acme_sign", "beta_sign"])), "provider_not_chosen")
		self.assert_closed(choose(tenant(["acme_sign"], {"sign_document": "old_sign.signer"})),
			"chosen_provider_unavailable")
		# A provider that is installed but not enabled on the site never counts.
		site = tenant(["acme_sign"])
		site.conf["sdk_enabled_apps"] = []
		self.assert_closed(choose(site), "no_provider")

	def test_cc_p664_b_invalid_manifest_requirement_is_refused(self):
		for version in ["", "1.2", ">=1.2", "~1.0.0", None]:
			with self.assertRaises(ValueError):
				choose(tenant(["acme_sign"]), version=version)


if __name__ == "__main__":
	unittest.main()
