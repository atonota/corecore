# SPDX-License-Identifier: MIT
"""CC-P409 (part 1): a module writes its approval steps in the `approval` field of `sdk_modules`.
Expected behaviour comes from task CC-P797:
- A fake module with two approval steps yields the right Frappe Workflow at migrate.
- An invalid declaration is refused and nothing is written.
- The declaration of a module closed on the site is not installed.

The tests call the migrate hook `platform_core.sdk.approval.install_workflows` on a local stand-in site.
"""

import copy
import importlib
import sys
import types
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


class _PermissionError(Exception):
	pass


class _ValidationError(Exception):
	pass


class _TimestampMismatchError(_ValidationError):
	pass


class _WorkflowTransitionError(_ValidationError):
	pass


class TrialSite:
	"""The "cc-p409" trial site: one Purchase Request under the two-step workflow of part 1."""

	def __init__(self, user, roles, writable=True):
		self.session = SimpleNamespace(user=user, data={})
		self.local = SimpleNamespace(site="cc-p409.localhost", session=self.session)
		self.conf = {}
		self.roles, self.writable, self.version = set(roles), writable, 1
		self.record = {"name": "PR-0001", "workflow_state": "Draft", "owner": "requester@example.test"}
		self.audit = []
		self.db = SimpleNamespace(exists=lambda doctype, name: doctype == "Purchase Request",
			get_value=lambda doctype, name, fields, for_update=False: (
				self.modified(), self.record["workflow_state"]))
		self.PermissionError, self.ValidationError = _PermissionError, _ValidationError
		self.TimestampMismatchError = _TimestampMismatchError
		vars(self)["_"] = lambda message, context=None: message

	def modified(self):
		return f"2026-12-28 12:00:0{self.version}"

	def throw(self, message, exc):
		raise exc(message)

	def whitelist(self, methods=None):
		return lambda function: function

	def check_permission(self, ptype):
		if not self.writable:
			raise _PermissionError("No permission for Purchase Request")

	def get_doc(self, *args, **record):
		if record:
			return SimpleNamespace(db_insert=lambda: self.audit.append(record))
		if args[0] == "Workflow":
			return SimpleNamespace(workflow_state_field="workflow_state", transitions=[
				SimpleNamespace(**row) for row in APPROVAL["transitions"]])
		return SimpleNamespace(doctype="Purchase Request", name="PR-0001", get=self.record.get,
			modified=self.modified(), check_permission=self.check_permission)

	def apply_workflow(self, doc, action):
		"""Frappe's apply_workflow: reload the record and take the action only for an allowed role."""
		state = self.record["workflow_state"]
		for row in APPROVAL["transitions"]:
			if row["state"] == state and row["action"] == action and row["allowed"] in self.roles:
				self.record["workflow_state"], self.version = row["next_state"], self.version + 1
				return self.get_doc("Purchase Request", "PR-0001")
		raise _WorkflowTransitionError("Not a valid Workflow Action")

	def approve(self, version):
		workflow = types.ModuleType("frappe.model.workflow")
		workflow.WorkflowTransitionError = _WorkflowTransitionError
		workflow.apply_workflow = self.apply_workflow
		workflow.get_workflow_name = lambda doctype: "buying.requests"
		modules = {"frappe": self, "frappe.model": types.ModuleType("frappe.model"),
			"frappe.model.workflow": workflow}
		with patch.dict("sys.modules", modules):
			sys.modules.pop("platform_core.approval_transition", None)
			endpoint = importlib.import_module("platform_core.approval_transition")
			return endpoint.apply_approval("Purchase Request", "PR-0001", "Approve", version)


class TestApprovalTransition(unittest.TestCase):
	"""CC-P409 (part 2), through the endpoint platform_core.approval_transition.apply_approval."""

	def test_cc_p409_a_authorized_approval_moves_to_next_step_with_person_and_time(self):
		site = TrialSite("manager@example.test", ["Purchase Manager"])
		reply = site.approve("2026-12-28 12:00:01")
		self.assertEqual((reply["state"], reply["modified"]), ("Manager Approved", "2026-12-28 12:00:02"))
		self.assertEqual(site.record["workflow_state"], "Manager Approved")
		log, activity = site.audit
		self.assertEqual((log["user"], log["reference_name"]), ("manager@example.test", "PR-0001"))
		self.assertIsNotNone(log["communication_date"])
		self.assertEqual(activity["event_code"], "record.approval_step")
		self.assertEqual(activity["parameters"], '["PR-0001", 1]')
		self.assertEqual(reply["actor"], "manager@example.test")
		self.assertEqual(reply["recorded_at"], str(log["communication_date"]))

	def test_cc_p409_b_unauthorized_request_is_refused_and_record_is_unchanged(self):
		for user, roles, writable in [
			("requester@example.test", ["Requester"], True),
			("director@example.test", ["Finance Director"], True),
			("manager@example.test", ["Purchase Manager"], False),
			("Guest", [], False),
		]:
			site = TrialSite(user, roles, writable)
			with self.subTest(user=user, writable=writable), self.assertRaises(_PermissionError):
				site.approve("2026-12-28 12:00:01")
			self.assertEqual((site.record["workflow_state"], site.version, site.audit), ("Draft", 1, []))

	def test_cc_p409_c_same_approval_twice_moves_once(self):
		site = TrialSite("manager@example.test", ["Purchase Manager", "Finance Director"])
		site.approve("2026-12-28 12:00:01")
		with self.assertRaises(_TimestampMismatchError):
			site.approve("2026-12-28 12:00:01")
		self.assertEqual((site.record["workflow_state"], site.version), ("Manager Approved", 2))
		self.assertEqual(len(site.audit), 2)
