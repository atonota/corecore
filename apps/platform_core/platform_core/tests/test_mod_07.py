# SPDX-License-Identifier: MIT
"""MOD-07 (CC-P468): the removal preview shows the capabilities that lose their provider.

Expected behaviour comes from task CC-P468:

- MOD-07-A: when the module being previewed is the chosen provider of a capability that an open
  module requires, the preview lists that dependent capability. A capability served by another
  open provider is not listed.
- MOD-07-B: the preview changes no data. The site config, the provider choice and the records stay
  as they were. An unauthorized role is refused before any capability is read.

The tests call the product entry point `platform_core.api.app_modules.preview_module_removal`.
Each company site is an isolated stand-in named `*.mod07.example.test`. The apps `mod_07`,
`mod_07_sign` and `mod_07_stamp` are fake and never call the network. The stand-in framework comes
from the MOD-01 test, so the test needs no Frappe bench.
"""

import copy
import sys
import unittest
from contextlib import ExitStack
from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.tests.test_mod_01 import BASE_FRAPPE, _AttrDict, api_app_modules, shell_app_modules

CONSUMER = "mod_07"
PROVIDER = "mod_07_sign"
OTHER_PROVIDER = "mod_07_stamp"
RANGE = ">=1.0.0,<2.0.0"
HOOKS = {
	CONSUMER: {
		"app_module_required_capabilities": {"sign_document": [RANGE], "stamp_document": [RANGE]},
	},
	PROVIDER: {
		"sdk_modules": [
			{"name": "signer", "version": "1.2.0", "actions": ["sign_document", "stamp_document"]},
		],
	},
	OTHER_PROVIDER: {
		"sdk_modules": [{"name": "stamper", "version": "1.5.0", "actions": ["stamp_document"]}],
	},
}
DOCTYPES = [{"name": "Signed Letter", "module": "Sign", "istable": 0, "issingle": 0, "is_virtual": 0}]


class Mod07Site:
	"""One isolated company site with its own config, roles and records."""

	def __init__(self, name: str, closed=(), roles=("System Manager",)):
		self.name = name
		self.config = _AttrDict(
			sdk_enabled_apps=[PROVIDER, OTHER_PROVIDER],
			closed_app_modules=list(closed),
			# The company chose the open stamp provider for stamp_document.
			sdk_providers={"stamp_document": f"{OTHER_PROVIDER}.stamper"},
		)
		self.roles = list(roles)
		self.records = {"Signed Letter": 3}
		self.hooks_read: list[tuple[str, str]] = []
		self.writes: list[str] = []

	def get_hooks(self, hook: str, app_name: str | None = None):
		self.hooks_read.append((hook, app_name))
		return HOOKS.get(app_name, {}).get(hook, [] if hook == "sdk_modules" else {})

	def get_all(self, doctype, filters=None, pluck=None, **_kw):
		if doctype == "Module Def":
			return ["Sign"] if filters == {"app_name": PROVIDER} else []
		return [row[pluck] for row in DOCTYPES]

	def only_for(self, roles, message=False):
		if not ({roles} if isinstance(roles, str) else set(roles)) & set(self.roles):
			raise BASE_FRAPPE.PermissionError("Role is not permitted.")

	def write(self, *args, **_kw):
		self.writes.append(str(args[:1]))

	def preview(self, app: str) -> dict:
		def throw(message="", exc=BASE_FRAPPE.ValidationError):
			raise exc(message)

		runtime = SimpleNamespace(
			conf=self.config,
			local=SimpleNamespace(site=self.name, conf=self.config, response=_AttrDict()),
			get_installed_apps=lambda **_kw: ["frappe", "platform_core", *HOOKS],
			get_hooks=self.get_hooks,
			get_attr=lambda path: None,
			get_all=self.get_all,
			db=SimpleNamespace(count=self.records.__getitem__, set_value=self.write, delete=self.write),
			only_for=self.only_for,
			throw=throw,
			_=lambda message, **_kw: message,
			PermissionError=BASE_FRAPPE.PermissionError,
			ValidationError=BASE_FRAPPE.ValidationError,
		)
		with ExitStack() as stack:
			stack.enter_context(patch.dict(sys.modules, {"frappe": runtime}))
			stack.enter_context(patch.object(BASE_FRAPPE, "get_site_config", return_value=self.config, create=True))
			for target in (shell_app_modules, api_app_modules):
				stack.enter_context(patch.object(target, "frappe", runtime))
				stack.enter_context(patch.object(target, "_", lambda message, **_kw: message))
			stack.enter_context(patch.object(shell_app_modules, "update_site_config", self.write))
			stack.enter_context(patch.object(shell_app_modules, "_endpoints_open", lambda *_a: True))
			session = patch.object(api_app_modules, "require_session", return_value="owner@example.test")
			stack.enter_context(session)
			return unwrap(api_app_modules.preview_module_removal)(module=app)


class TestPreviewShowsDependentCapabilities(unittest.TestCase):
	"""MOD-07-A."""

	def test_mod_07_a_closing_required_provider_lists_dependent_capabilities(self):
		alpha = Mod07Site("alpha.mod07.example.test")

		preview = alpha.preview(PROVIDER)

		# Only sign_document loses its provider. stamp_document keeps the open stamp provider.
		self.assertEqual(preview["dependent_capabilities"], [
			{
				"module": CONSUMER,
				"capability": "sign_document",
				"version": RANGE,
				"provider": f"{PROVIDER}.signer",
				"reason": "no_provider",
			},
		])
		self.assertEqual((preview["record_count"], preview["read_only"]), (3, True))
		self.assertEqual(preview["data_loss"]["records"], 3)
		self.assertFalse(preview["data_loss"]["deletion_approved"])
		# The company chose the stamp provider, so closing it breaks only stamp_document.
		self.assertEqual(alpha.preview(OTHER_PROVIDER)["dependent_capabilities"], [
			{
				"module": CONSUMER,
				"capability": "stamp_document",
				"version": RANGE,
				"provider": f"{OTHER_PROVIDER}.stamper",
				"reason": "chosen_provider_unavailable",
			},
		])
		# Closing the consumer itself breaks no required capability on this site.
		self.assertEqual(alpha.preview(CONSUMER)["dependent_capabilities"], [])

	def test_mod_07_a_closed_consumer_of_another_company_is_not_listed(self):
		beta = Mod07Site("beta.mod07.example.test", closed=[CONSUMER])
		self.assertEqual(beta.preview(PROVIDER)["dependent_capabilities"], [])
		# The first company still sees its own open consumer.
		alpha = Mod07Site("alpha-two.mod07.example.test")
		dependents = alpha.preview(PROVIDER)["dependent_capabilities"]
		self.assertEqual([row["module"] for row in dependents], [CONSUMER])


class TestPreviewChangesNothing(unittest.TestCase):
	"""MOD-07-B."""

	def test_mod_07_b_preview_keeps_config_provider_and_records(self):
		site = Mod07Site("gamma.mod07.example.test")
		config_before = copy.deepcopy(dict(site.config))

		first = site.preview(PROVIDER)
		second = site.preview(PROVIDER)

		self.assertEqual(first, second)
		self.assertEqual(site.writes, [])
		self.assertEqual(dict(site.config), config_before)
		self.assertEqual(site.records, {"Signed Letter": 3})
		self.assertIn(PROVIDER, site.config["sdk_enabled_apps"])
		self.assertNotIn(PROVIDER, site.config["closed_app_modules"])

	def test_mod_07_b_unauthorized_role_is_refused_before_capabilities_are_read(self):
		site = Mod07Site("delta-viewer.mod07.example.test", roles=("Desk User",))
		with self.assertRaises(BASE_FRAPPE.PermissionError):
			site.preview(PROVIDER)
		self.assertEqual(site.hooks_read, [])
		self.assertEqual(site.writes, [])


if __name__ == "__main__":
	unittest.main()
