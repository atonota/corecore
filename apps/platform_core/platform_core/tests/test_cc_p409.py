# SPDX-License-Identifier: MIT
"""CC-P409 (part 1): a module writes its approval steps in the `approval` field of `sdk_modules`.
Expected behaviour comes from task CC-P797:
- A fake module with two approval steps yields the right Frappe Workflow at migrate.
- An invalid declaration is refused and nothing is written.
- The declaration of a module closed on the site is not installed.

The tests call the migrate hook `platform_core.sdk.approval.install_workflows` on a local stand-in site.
"""

import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.sdk.approval import install_workflows

APPROVAL = {
	"doctype": "Purchase Request",
	"states": [
		{"state": "Draft", "doc_status": 0, "allow_edit": "Requester"},
		{"state": "Manager Approved", "doc_status": 0, "allow_edit": "Purchase Manager"},
		{"state": "Approved", "doc_status": 1, "allow_edit": "Finance Director"},
	],
	"transitions": [
		{"state": "Draft", "action": "Approve", "next_state": "Manager Approved", "allowed": "Purchase Manager"},
		{"state": "Manager Approved", "action": "Approve", "next_state": "Approved", "allowed": "Finance Director"},
	],
}


def module_hook(approval):
	return {"name": "requests", "version": "1.0.0", "actions": ["list_requests"], "approval": approval}


class Site:
	"""One company site with the fake `buying` module and a store of written documents."""

	def __init__(self, approval, closed=(), existing=()):
		self.records = {key: {} for key in existing}
		self.conf = {"sdk_enabled_apps": ["buying"], "closed_app_modules": list(closed)}
		self.get_installed_apps = lambda: ["frappe", "platform_core", "buying"]
		self.approval = approval
		self.db = SimpleNamespace(exists=lambda doctype, name: (doctype, name) in self.records)

	def get_hooks(self, hook, app_name=None):
		return [module_hook(self.approval)] if hook == "sdk_modules" and app_name == "buying" else []

	def get_doc(self, *args):
		if len(args) == 2:
			return Record(self, {"doctype": args[0], **self.records[args]})
		return Record(self, dict(args[0]))

	def written(self, doctype):
		return {name: fields for (kind, name), fields in self.records.items() if kind == doctype}


class Record(SimpleNamespace):
	def __init__(self, site, fields):
		super().__init__(**fields)
		self._site = site

	def update(self, values):
		self.__dict__.update(values)

	def _store(self, **_flags):
		fields = {k: v for k, v in vars(self).items() if not k.startswith("_")}
		name_field = {"Workflow": "workflow_name", "Workflow State": "workflow_state_name",
			"Workflow Action Master": "workflow_action_name", "Role": "role_name"}[fields["doctype"]]
		self._site.records[(fields["doctype"], fields[name_field])] = fields

	insert = save = _store


def migrate(site):
	with patch.dict("sys.modules", {"frappe": site}):
		install_workflows()


class TestApprovalDeclaration(unittest.TestCase):
	def test_cc_p409_two_step_module_yields_frappe_workflow(self):
		site = Site(copy.deepcopy(APPROVAL))
		migrate(site)
		workflow = site.written("Workflow")["buying.requests"]
		self.assertEqual(workflow["document_type"], "Purchase Request")
		self.assertEqual((workflow["is_active"], workflow["workflow_state_field"]), (1, "workflow_state"))
		self.assertEqual(workflow["states"], [
			{"state": "Draft", "doc_status": "0", "allow_edit": "Requester"},
			{"state": "Manager Approved", "doc_status": "0", "allow_edit": "Purchase Manager"},
			{"state": "Approved", "doc_status": "1", "allow_edit": "Finance Director"},
		])
		self.assertEqual(workflow["transitions"], [
			{"state": "Draft", "action": "Approve", "next_state": "Manager Approved",
				"allowed": "Purchase Manager", "allow_self_approval": 0},
			{"state": "Manager Approved", "action": "Approve", "next_state": "Approved",
				"allowed": "Finance Director", "allow_self_approval": 0},
		])
		self.assertEqual(set(site.written("Workflow State")), {"Draft", "Manager Approved", "Approved"})
		self.assertEqual(set(site.written("Workflow Action Master")), {"Approve"})
		self.assertEqual(set(site.written("Role")), {"Requester", "Purchase Manager", "Finance Director"})

	def test_cc_p409_second_migrate_updates_the_same_workflow(self):
		site = Site(copy.deepcopy(APPROVAL), existing=[("Workflow", "buying.requests")])
		migrate(site)
		self.assertEqual(list(site.written("Workflow")), ["buying.requests"])
		self.assertEqual(len(site.written("Workflow")["buying.requests"]["transitions"]), 2)

	def test_cc_p409_invalid_declaration_is_refused(self):
		def variant(change):
			approval = copy.deepcopy(APPROVAL)
			change(approval)
			return approval

		broken = [
			variant(lambda spec: spec["transitions"][1].update(next_state="Paid")),
			variant(lambda spec: spec["transitions"].append(
				{"state": "Approved", "action": "Reopen", "next_state": "Draft", "allowed": "Finance Director"})),
			variant(lambda spec: spec["transitions"][0].update(allowed="")),
			variant(lambda spec: spec.update(condition="doc.grand_total > 0")),
			variant(lambda spec: spec.update(states=spec["states"][:1])),
		]
		for approval in broken:
			site = Site(approval)
			with self.subTest(approval=approval), self.assertRaises(ValueError):
				migrate(site)
			self.assertEqual(site.records, {})

	def test_cc_p409_closed_module_declaration_is_not_installed(self):
		site = Site(copy.deepcopy(APPROVAL), closed=["buying"])
		migrate(site)
		self.assertEqual(site.records, {})
