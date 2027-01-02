# SPDX-License-Identifier: MIT
"""MOD-04 (CC-P465): a module declares the capabilities it needs before it opens.

Expected behaviour comes from task CC-P465:

- MOD-04-A: a required capability without a provider stops the module from opening. The response
  names the missing capability. The site config is not written.
- MOD-04-B: a module without a required capability opens without any provider. An install
  requirement (Frappe `required_apps`) is not a runtime capability. An unauthorized role is
  refused before any capability is read.

The tests call the product entry point `platform_core.api.app_modules.set_module_state`. Each
company site is an isolated stand-in named `*.mod04.example.test`. The provider app `mod_04_sign`
is fake and never calls the network. The stand-in framework comes from the MOD-01 test.
"""

import sys
import unittest
from contextlib import ExitStack
from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.tests.test_mod_01 import (
	BASE_FRAPPE,
	_AttrDict,
	_NoOpLock,
	api_app_modules,
	shell_app_modules,
)

# The MOD-01 loader imports the product under stand-ins and then drops them from sys.modules.
ModuleCapabilityError = api_app_modules.require_capabilities.__globals__["ModuleCapabilityError"]

CONSUMER = "mod_04"
OPTIONAL_CONSUMER = "mod_04_notes"
PROVIDER = "mod_04_sign"
SIGN_RANGE = ">=1.0.0,<2.0.0"
HOOKS = {
	CONSUMER: {
		"required_apps": [PROVIDER],
		"app_module_required_capabilities": {"sign_document": [SIGN_RANGE], "stamp_document": [SIGN_RANGE]},
	},
	OPTIONAL_CONSUMER: {"required_apps": [PROVIDER]},
	PROVIDER: {
		"sdk_modules": [
			{"name": "signer", "version": "1.2.0", "actions": ["sign_document", "stamp_document"]},
		],
	},
}


class Mod04Site:
	"""One isolated company site with its own config, roles and installed apps."""

	def __init__(
		self, name: str, enabled_apps=(PROVIDER,), roles=("System Manager",), hooks=None,
		closed=(CONSUMER, OPTIONAL_CONSUMER),
	):
		self.name = name
		self.config = _AttrDict(sdk_enabled_apps=list(enabled_apps), closed_app_modules=list(closed))
		self.roles = list(roles)
		self.hooks_read: list[tuple[str, str]] = []
		self.writes: list[str] = []
		self.hook_values = HOOKS if hooks is None else hooks
		self.response = _AttrDict()

	def get_hooks(self, hook: str, app_name: str | None = None):
		self.hooks_read.append((hook, app_name))
		return self.hook_values.get(app_name, {}).get(hook, [] if hook == "sdk_modules" else {})

	def only_for(self, roles, message=False):
		if not ({roles} if isinstance(roles, str) else set(roles)) & set(self.roles):
			raise BASE_FRAPPE.PermissionError("Role is not permitted.")

	def update_site_config(self, key, new_setting, validate=True):
		self.writes.append(key)
		self.config[key] = new_setting

	def open(self, app: str, enabled: bool = True) -> dict:
		def throw(message="", exc=BASE_FRAPPE.ValidationError):
			raise exc(message)

		runtime = SimpleNamespace(
			conf=self.config,
			local=SimpleNamespace(site=self.name, conf=self.config, response=self.response),
			get_installed_apps=lambda **_kw: ["frappe", "platform_core", *self.hook_values],
			get_hooks=self.get_hooks,
			get_attr=lambda path: None,
			get_site_config=lambda **_kw: _AttrDict(self.config),
			only_for=self.only_for,
			throw=throw,
			_=lambda message, **_kw: message,
			PermissionError=BASE_FRAPPE.PermissionError,
			ValidationError=BASE_FRAPPE.ValidationError,
		)
		gate = SimpleNamespace(require_allowed=lambda _app: None, refusal=lambda _app: None)
		with ExitStack() as stack:
			stack.enter_context(patch.dict(sys.modules, {"frappe": runtime}))
			for target in (shell_app_modules, api_app_modules):
				stack.enter_context(patch.object(target, "frappe", runtime))
				stack.enter_context(patch.object(target, "_", lambda message, **_kw: message))
			stack.enter_context(patch.object(shell_app_modules, "filelock", _NoOpLock))
			write = patch.object(shell_app_modules, "update_site_config", self.update_site_config)
			stack.enter_context(write)
			session = patch.object(api_app_modules, "require_session", return_value="owner@example.test")
			stack.enter_context(session)
			stack.enter_context(patch.object(api_app_modules, "market_gate", return_value=gate))
			return unwrap(api_app_modules.set_module_state)(module=app, enabled=enabled)


class TestRequiredCapabilityStopsActivation(unittest.TestCase):
	"""MOD-04-A."""

	def test_mod_04_a_required_capability_without_provider_stops_activation_and_names_it(self):
		# The provider app is installed, so the install requirement holds, but it is not open.
		alpha = Mod04Site("alpha.mod04.example.test", enabled_apps=())
		beta = Mod04Site("beta.mod04.example.test")

		with self.assertRaises(ModuleCapabilityError) as refused:
			alpha.open(CONSUMER)

		self.assertEqual(refused.exception.http_status_code, 422)
		self.assertEqual(alpha.response["module_capability_error"], {
			"code": "ModuleCapabilityError",
			"module": CONSUMER,
			"missing": ["sign_document", "stamp_document"],
			"details": [
				{"capability": "sign_document", "version": SIGN_RANGE, "reason": "no_provider"},
				{"capability": "stamp_document", "version": SIGN_RANGE, "reason": "no_provider"},
			],
		})
		self.assertEqual(alpha.writes, [])
		self.assertIn(CONSUMER, alpha.config["closed_app_modules"])

		# Another company with an open provider opens the same module. Alpha stays closed.
		self.assertEqual(beta.open(CONSUMER), {"module": CONSUMER, "enabled": True})
		self.assertNotIn(CONSUMER, beta.config["closed_app_modules"])
		self.assertIn(CONSUMER, alpha.config["closed_app_modules"])

	def test_mod_04_a_only_the_missing_capability_is_named(self):
		signer = {"name": "signer", "version": "1.2.0", "actions": ["sign_document"]}
		hooks = {**HOOKS, PROVIDER: {"sdk_modules": [signer]}}
		site = Mod04Site("gamma.mod04.example.test", hooks=hooks)
		with self.assertRaises(ModuleCapabilityError):
			site.open(CONSUMER)
		self.assertEqual(site.response["module_capability_error"]["missing"], ["stamp_document"])

		invalid = {**HOOKS, CONSUMER: {"app_module_required_capabilities": {"sign_document": ["1.0"]}}}
		site = Mod04Site("delta.mod04.example.test", hooks=invalid)
		with self.assertRaises(ModuleCapabilityError):
			site.open(CONSUMER)
		self.assertEqual(site.response["module_capability_error"]["details"],
			[{"capability": "sign_document", "version": "1.0", "reason": "invalid_requirement"}])


class TestModuleWithoutRequiredCapability(unittest.TestCase):
	"""MOD-04-B."""

	def test_mod_04_b_module_without_required_capability_opens_without_provider(self):
		site = Mod04Site("alpha-optional.mod04.example.test", enabled_apps=())
		self.assertEqual(site.open(OPTIONAL_CONSUMER), {"module": OPTIONAL_CONSUMER, "enabled": True})
		self.assertNotIn("module_capability_error", site.response)
		self.assertNotIn(("required_apps", OPTIONAL_CONSUMER), site.hooks_read)
		# Closing a module never reads its capabilities.
		closing = Mod04Site("alpha-close.mod04.example.test", enabled_apps=())
		self.assertEqual(closing.open(CONSUMER, enabled=False), {"module": CONSUMER, "enabled": False})
		self.assertEqual(closing.hooks_read, [])

	def test_mod_04_b_unauthorized_role_is_refused_before_capabilities_are_read(self):
		site = Mod04Site("beta-viewer.mod04.example.test", roles=("Desk User",))
		with self.assertRaises(BASE_FRAPPE.PermissionError):
			site.open(CONSUMER)
		self.assertEqual(site.hooks_read, [])
		self.assertEqual(site.writes, [])
		self.assertIn(CONSUMER, site.config["closed_app_modules"])


if __name__ == "__main__":
	unittest.main()
