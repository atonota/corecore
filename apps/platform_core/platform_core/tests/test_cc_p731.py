# SPDX-License-Identifier: MIT
"""CC-P731 (HYB-REF02): a field request goes through assignment and a second-role approval.

The tests call `platform_core.sdk.field_request`, the product entry point. The Workflow comes from
the module declaration through `platform_core.sdk.approval.workflow_document` (CC-P409). Two
isolated company sites stand in for the trial bench. Only the Frappe boundary is a test double:
`apply_workflow` copies frappe/model/workflow.py at 1e59ebb (reload at line 128, roles at
`get_transitions`, owner-only self approval at line 307, write permission at save).

- A: request, assignment and completion run on both sites. An AI suggestion writes nothing; only a
  human session assigns.
- B: the assignee who also holds the approving role cannot approve their own work. A suggestion or
  user of another site and a stale version are refused. With the model closed manual work goes on.
"""

import json
import sys
import types
import unittest
from unittest.mock import patch

import platform_core.ai
import platform_core.model_gateway
from platform_core.sdk import field_request as flow
from platform_core.sdk.approval import workflow_document

HOOK = {"name": "field_requests", "approval": {
	"doctype": "Field Request",
	"states": [
		{"state": "Open", "doc_status": 0, "allow_edit": "Requester"},
		{"state": "Completed", "doc_status": 0, "allow_edit": "Technician"},
		{"state": "Approved", "doc_status": 1, "allow_edit": "Field Supervisor"},
	],
	"transitions": [
		{"state": "Open", "action": "Complete", "next_state": "Completed", "allowed": "Technician",
			"allow_self_approval": True},
		{"state": "Completed", "action": "Approve", "next_state": "Approved", "allowed": "Field Supervisor"},
	],
}}
DOCTYPE_ROLES = {"Requester", "Technician", "Field Supervisor"}


class Denied(Exception):
	pass


class Stale(Exception):
	pass


class Site:
	"""One company site: users and roles, the Field Request records, the Workflow and the model switch."""

	def __init__(self, host):
		self.host, self.ai_enabled, self.principal = host, True, "human_session"
		self.users = {f"requester@{host}": {"Requester"}, f"tech@{host}": {"Technician", "Field Supervisor"},
			f"supervisor@{host}": {"Field Supervisor"}, f"viewer@{host}": set()}
		self.workflow = workflow_document("field_app", HOOK)
		self.records, self.todos, self.user = {}, [], f"requester@{host}"
		self.records["FR-1"] = Record(self, name="FR-1", owner=self.user, workflow_state="Open", docstatus=0,
			modified="1", description="Broken pump at the north gate")

	def module(self, name, **attrs):
		return types.SimpleNamespace(__name__=name, **attrs)

	def modules(self):
		frappe = self.module("frappe", PermissionError=Denied, ValidationError=ValueError,
			TimestampMismatchError=Stale, _=lambda text, context=None: text, get_doc=lambda _t, name: self.records[name],
			local=types.SimpleNamespace(site=self.host), session=types.SimpleNamespace(user=self.user),
			db=types.SimpleNamespace(get_value=lambda _t, filters, _f: filters["name"] if filters["name"] in self.users else None))
		workflow = self.module("frappe.model.workflow", get_transitions=self.get_transitions, apply_workflow=self.apply_workflow)
		assign_to = self.module("frappe.desk.form.assign_to", add=self.add_assignment)
		access = self.module("platform_core.ai.access", require_human=self.require_human)
		api = self.module("platform_core.model_gateway.api", complete=self.complete)
		return {"frappe": frappe, "frappe.model": self.module("frappe.model", workflow=workflow),
			"frappe.model.workflow": workflow, "frappe.desk": self.module("frappe.desk"),
			"frappe.desk.form": self.module("frappe.desk.form", assign_to=assign_to),
			"frappe.desk.form.assign_to": assign_to, "platform_core.ai.access": access,
			"platform_core.model_gateway.api": api}

	def call(self, user, function, *args, **kwargs):
		self.user = user
		modules = self.modules()
		with patch.dict(sys.modules, modules), \
			patch.object(platform_core.ai, "access", modules["platform_core.ai.access"], create=True), \
			patch.object(platform_core.model_gateway, "api", modules["platform_core.model_gateway.api"], create=True):
			return function(*args, **kwargs)

	def require_human(self, stage, tool=None):
		if self.principal != "human_session":
			raise Denied("This action needs a human session.")

	def complete(self, route, messages, schema=None, limit=None):
		if not self.ai_enabled:
			raise Denied("AI is disabled on this site.")
		return {"text": json.dumps({"assignee": f"tech@{self.host}", "reason": "Closest technician"})}

	def add_assignment(self, args):
		doc = self.records[args["name"]]
		doc.check_permission("write")
		doc.fields["_assign"] = json.dumps(args["assign_to"])
		self.todos.append((args["name"], args["assign_to"][0]))
		return args["assign_to"]

	def get_transitions(self, doc):
		doc.check_permission("read")
		roles = self.users[self.user]
		return [row for row in self.workflow["transitions"]
			if row["state"] == doc.get("workflow_state") and row["allowed"] in roles]

	def apply_workflow(self, values, action):
		doc = self.records[values["name"]]  # Frappe reloads the document and drops the client version.
		transition = next((row for row in self.get_transitions(doc) if row["action"] == action), None)
		if transition is None:
			raise Denied("Not a valid Workflow Action")
		if not (transition["allow_self_approval"] or self.user != doc.get("owner")):
			raise Denied("Self approval is not allowed")
		state = next(row for row in self.workflow["states"] if row["state"] == transition["next_state"])
		doc.check_permission("write")
		doc.fields.update(workflow_state=state["state"], docstatus=int(state["doc_status"]),
			modified=str(int(doc.modified) + 1))
		return doc


class Record:
	def __init__(self, site, **fields):
		self.site, self.fields = site, fields

	def get(self, key):
		return self.fields.get(key)

	@property
	def modified(self):
		return self.fields["modified"]

	def check_permission(self, _permission):
		if not self.site.users[self.site.user] & DOCTYPE_ROLES:
			raise Denied("No permission for Field Request")

	def as_dict(self):
		return dict(self.fields, doctype="Field Request")


def run_flow(site, version="1"):
	site.call(f"requester@{site.host}", flow.assign, "Field Request", "FR-1", f"tech@{site.host}", version)
	site.call(f"tech@{site.host}", flow.act, "Field Request", "FR-1", "Complete", version)
	return site.call(f"supervisor@{site.host}", flow.act, "Field Request", "FR-1", "Approve", str(int(version) + 1))


class TestFieldRequestFlow(unittest.TestCase):
	def setUp(self):
		self.a, self.b = Site("ref02-a.example.test"), Site("ref02-b.example.test")

	def test_cc_p731_a_request_assignment_and_completion_on_two_sites(self):
		for site in (self.a, self.b):
			suggestion = site.call(f"requester@{site.host}", flow.suggest_assignee, "Field Request", "FR-1",
				"field", [f"tech@{site.host}", f"supervisor@{site.host}"])
			self.assertEqual((suggestion["assignee"], suggestion["needs_human_approval"]), (f"tech@{site.host}", True))
			self.assertEqual((site.todos, site.records["FR-1"].get("_assign")), ([], None))
			site.principal = "agent_token"
			with self.assertRaises(Denied):
				site.call(f"requester@{site.host}", flow.assign, "Field Request", "FR-1", suggestion["assignee"],
					suggestion["version"], suggestion["site"])
			site.principal = "human_session"
			with self.assertRaises(Denied):
				site.call(f"viewer@{site.host}", flow.act, "Field Request", "FR-1", "Complete", "1")
			done = run_flow(site)
			self.assertEqual((done.get("workflow_state"), done.get("docstatus")), ("Approved", 1))
			self.assertEqual(site.todos, [("FR-1", f"tech@{site.host}")])

	def test_cc_p731_b_assignee_with_second_role_cannot_approve_own_work(self):
		site = self.a
		site.call(f"requester@{site.host}", flow.assign, "Field Request", "FR-1", f"tech@{site.host}", "1")
		site.call(f"tech@{site.host}", flow.act, "Field Request", "FR-1", "Complete", "1")
		with self.assertRaisesRegex(Denied, "second person"):
			site.call(f"tech@{site.host}", flow.act, "Field Request", "FR-1", "Approve", "2")
		self.assertEqual(site.records["FR-1"].get("workflow_state"), "Completed")

	def test_cc_p731_b_cross_site_link_and_stale_version_are_refused(self):
		suggestion = self.a.call(f"requester@{self.a.host}", flow.suggest_assignee, "Field Request", "FR-1",
			"field", [f"tech@{self.a.host}"])
		requester_b = f"requester@{self.b.host}"
		for assignee, site_name in ((suggestion["assignee"], suggestion["site"]), (f"tech@{self.a.host}", None),
				(f"tech@{self.b.host}", self.a.host)):
			with self.subTest(assignee=assignee), self.assertRaisesRegex(Denied, "not a user of this site"):
				self.b.call(requester_b, flow.assign, "Field Request", "FR-1", assignee, "1", site_name)
		self.assertEqual(self.b.todos, [])
		self.b.call(requester_b, flow.assign, "Field Request", "FR-1", f"tech@{self.b.host}", "1")
		self.b.call(f"tech@{self.b.host}", flow.act, "Field Request", "FR-1", "Complete", "1")
		with self.assertRaises(Stale):
			self.b.call(f"supervisor@{self.b.host}", flow.act, "Field Request", "FR-1", "Approve", "1")
		with self.assertRaises(Stale):
			self.b.call(requester_b, flow.assign, "Field Request", "FR-1", f"supervisor@{self.b.host}", "1")
		self.assertEqual(self.b.records["FR-1"].get("workflow_state"), "Completed")

	def test_cc_p731_b_model_closed_keeps_manual_work_going(self):
		for site in (self.a, self.b):
			site.ai_enabled = False
			with self.assertRaisesRegex(Denied, "AI is disabled"):
				site.call(f"requester@{site.host}", flow.suggest_assignee, "Field Request", "FR-1", "field",
					[f"tech@{site.host}"])
			self.assertEqual(run_flow(site).get("workflow_state"), "Approved")


if __name__ == "__main__":
	unittest.main()
