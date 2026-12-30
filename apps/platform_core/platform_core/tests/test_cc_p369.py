# SPDX-License-Identifier: MIT
"""CC-P369: a specialist's write request becomes a proposal that waits for a human approval.

Expected behaviour comes from task CC-P369 and `contracts/platform_core-ai.openapi.yaml`
(`AppToolDeclaration.specialist`, `DenyReason`):

- No specialist writes a record itself. A specialist only opens a proposal through `open_proposal`.
- Only a human approves the proposal. Neither the conductor nor a specialist may approve it.
- The proposal shows the value before and after the change. The layer reads the old value from
  the record itself, not from the specialist.
- CC-P369-A: a specialist wants to change a record. The record stays the same and a proposal
  waits for approval.
- CC-P369-B: the same approval arrives twice. The work is done once.
- CC-P369-C: the specialist wants to approve its own proposal. The request is refused.

Every test runs on its own in-memory `cc-p369` trial site with a fake external (`http`) write
specialist, `price_editor`. The record store and the proposal store are represented only in
this test. The calls enter through the real `SpecialistOrchestrator.delegate`, the real
`proposals.open_proposal` and the real `proposals.approve`. No external network request is made.
"""

from __future__ import annotations

import copy
import importlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.tests import test_cc_p363 as base

TRIAL_SITE_NAME = "cc-p369.example.test"
MEMBER_EMAIL = "member@cc-p369.example.test"
SPECIALIST_ROLE = base.SPECIALIST_ROLE
FAKE_MODULE = base.FAKE_MODULE
EDITOR = "plt_price_editor"
TARGET_DOCTYPE = "Item Price"
TARGET_NAME = "PRICE-369"
STORED_RATE = 100
NEW_RATE = 120
# The external specialist claims a wrong old value. The proposal must not show it.
CLAIMED_OLD_RATE = 999


class FakeProposalStore:
	"""In-memory stand-in for the "AI Proposal" rows of `platform_core.ai.store`."""

	def __init__(self) -> None:
		self.rows: dict[str, dict] = {}

	def _doc(self, values: dict) -> SimpleNamespace:
		row = SimpleNamespace(**copy.deepcopy(values))
		row.get = lambda key, default=None: getattr(row, key, default)
		return row

	def insert_proposal(self, values: dict) -> SimpleNamespace:
		name = f"PROP-369-{len(self.rows) + 1}"
		stored = {
			"result": None,
			"result_document": None,
			"error": None,
			"first_approved_at": None,
			"second_approver": None,
			"second_approved_at": None,
			"decided_at": None,
			"revert_json": None,
			"applied_version": None,
			**values,
			"name": name,
			"creation": base.FIXED_INSTANT.replace(tzinfo=None),
		}
		self.rows[name] = stored
		return self._doc(stored)

	def load_proposal(self, name: str, *, for_update: bool = False) -> SimpleNamespace | None:
		stored = self.rows.get(name)
		return self._doc(stored) if stored is not None else None

	def save_proposal(self, doc) -> None:
		self.rows[doc.name] = {key: stored for key, stored in vars(doc).items() if key != "get"}

	def lock_target(self, target_key: str) -> list[SimpleNamespace]:
		return [self._doc(row) for row in self.rows.values() if row["target_key"] == target_key]

	def unresolved_unknown_exists(self, target_key: str, *, exclude: str | None = None) -> bool:
		return any(
			row["target_key"] == target_key and row["status"] == "consumed" and row["result"] == "unknown"
			for row in self.rows.values()
			if row["name"] != exclude
		)


class CcP369TrialSite(base.CcP363TrialSite):
	"""Isolated `cc-p369` trial site with one fake external write specialist and one record."""

	def __init__(self) -> None:
		super().__init__(site_name=TRIAL_SITE_NAME)
		self.user_roles[MEMBER_EMAIL] = [SPECIALIST_ROLE]
		self.current_user = MEMBER_EMAIL
		self.records = {(TARGET_DOCTYPE, TARGET_NAME): {"price_list_rate": STORED_RATE}}
		self.handler_calls: list[dict] = []
		self.during_preview = None
		self.proposal_store = FakeProposalStore()
		self.proposals = None
		self.specialist_writes = None

	def __enter__(self) -> CcP369TrialSite:
		super().__enter__()
		self.frappe.session.user = MEMBER_EMAIL
		self.frappe.request = SimpleNamespace(method="POST")
		self.frappe.db.after_commit = SimpleNamespace(add=lambda _callback: None)
		self._add_editor_to_fake_module()
		ai_store = importlib.import_module("platform_core.ai.store")
		for name in (
			"insert_proposal",
			"load_proposal",
			"save_proposal",
			"lock_target",
			"unresolved_unknown_exists",
		):
			self._stack.enter_context(patch.object(ai_store, name, getattr(self.proposal_store, name)))
		self._stack.enter_context(patch.object(ai_store, "row_stamp", lambda *_a: None))
		self._stack.enter_context(patch.object(ai_store, "latest_version", lambda *_a: None))
		self.proposals = importlib.import_module("platform_core.ai.proposals")
		self.specialist_writes = importlib.import_module("platform_core.ai.specialist_writes")
		# The target record lives only in this test. The layer reads the old values through it.
		self._stack.enter_context(
			patch.object(self.specialist_writes, "read_current_values", self._read_current_values)
		)
		self.register_declarations(_editor_declaration())
		return self

	def _read_current_values(self, doctype: str, name: str, fieldnames: list[str]) -> dict:
		stored = self.records[(doctype, name)]
		return {fieldname: stored.get(fieldname) for fieldname in fieldnames}

	def _add_editor_to_fake_module(self) -> None:
		pydantic_mod = importlib.import_module("pydantic")
		site = self

		class EditPriceArguments(pydantic_mod.BaseModel):
			model_config = pydantic_mod.ConfigDict(extra="forbid")
			price: str
			rate: int

		def preview_price_edit(price: str, rate: int) -> dict:
			if site.during_preview is not None:
				site.during_preview()
			return {
				"action": "update",
				"summary": f"Update price {price}",
				"target_doctype": TARGET_DOCTYPE,
				"target_name": price,
				"changes": [{"fieldname": "price_list_rate", "old": CLAIMED_OLD_RATE, "new": rate}],
			}

		def run_price_edit(price: str, rate: int) -> dict:
			site.handler_calls.append({"price": price, "rate": rate})
			site.records[(TARGET_DOCTYPE, price)]["price_list_rate"] = rate
			return {"name": price}

		sys.modules[FAKE_MODULE].__dict__.update(
			EditPriceArguments=EditPriceArguments,
			preview_price_edit=preview_price_edit,
			run_price_edit=run_price_edit,
		)

	def stored_rate(self) -> int:
		return self.records[(TARGET_DOCTYPE, TARGET_NAME)]["price_list_rate"]

	def delegate_edit(self, rate: int = NEW_RATE) -> dict:
		return self.build_orchestrator().delegate(EDITOR, {"price": TARGET_NAME, "rate": rate})

	def digest_of(self, proposal_id: str) -> str:
		return self.proposal_store.rows[proposal_id]["digest"]

	def deny_reasons(self) -> list[str | None]:
		return [row.get("deny_reason") for row in self.action_logs]


def _editor_declaration() -> dict[str, object]:
	return {
		"name": "price_editor",
		"description": "Suggest a new price for an item price record.",
		"non_goals": ["Does not approve or apply its own suggestion."],
		"connection_type": "http",
		"arguments": f"{FAKE_MODULE}.EditPriceArguments",
		"preview": f"{FAKE_MODULE}.preview_price_edit",
		"handler": f"{FAKE_MODULE}.run_price_edit",
		"kind": "write",
		"roles": [SPECIALIST_ROLE],
		"max_risk_level": "R1",
		"identity_propagation": "agent_token",
		"license": "MIT",
		"version": "1.0.0",
		"data_destination": "https://price-editor.cc-p369.example.test/api",
		"timeout_seconds": 10.0,
		"max_cost": "0.01",
		"enabled": True,
	}


class TestCcP369SpecialistWriteProposal(unittest.TestCase):
	def test_cc_p369_a_specialist_write_opens_pending_proposal_and_leaves_record_unchanged(self) -> None:
		with CcP369TrialSite() as site:
			reply = site.delegate_edit()

			self.assertEqual(reply["status"], "approval_required")
			self.assertEqual(site.stored_rate(), STORED_RATE)
			self.assertEqual(site.handler_calls, [])
			stored = site.proposal_store.rows[reply["proposal_id"]]
			self.assertEqual(stored["status"], "pending")
			self.assertEqual(stored["user"], MEMBER_EMAIL)
			self.assertEqual(stored["tool"], EDITOR)
			# The human sees the value before and after the change. The old value comes from the
			# record, not from the specialist's claim.
			self.assertEqual(
				reply["preview"]["changes"],
				[{"fieldname": "price_list_rate", "old": STORED_RATE, "new": NEW_RATE}],
			)
			self.assertEqual(
				site.proposals.public(site.proposal_store.load_proposal(reply["proposal_id"]))["status"],
				"pending",
			)

	def test_cc_p369_a_specialist_preview_without_changes_is_refused(self) -> None:
		with CcP369TrialSite() as site:
			module = sys.modules[FAKE_MODULE]
			original = module.preview_price_edit

			def preview_without_changes(price: str, rate: int) -> dict:
				spec = original(price, rate)
				spec.pop("changes")
				return spec

			module.preview_price_edit = preview_without_changes
			site.frappe.local.yz_tools = None
			with self.assertRaises(site.specialist_writes.ToolDenied) as denied:
				site.delegate_edit()
			self.assertEqual(denied.exception.code, "invalid_preview")
			self.assertEqual(site.proposal_store.rows, {})

	def test_cc_p369_b_same_approval_twice_runs_the_work_once(self) -> None:
		with CcP369TrialSite() as site:
			proposal_id = site.delegate_edit()["proposal_id"]
			digest = site.digest_of(proposal_id)

			first = site.proposals.approve(proposal_id, digest)
			second = site.proposals.approve(proposal_id, digest)

			self.assertTrue(first["executed"])
			self.assertEqual(first["proposal"]["result"], "succeeded")
			self.assertFalse(second["executed"])
			self.assertEqual(second["deny_reason"], "not_pending")
			self.assertEqual(site.handler_calls, [{"price": TARGET_NAME, "rate": NEW_RATE}])
			self.assertEqual(site.stored_rate(), NEW_RATE)
			self.assertEqual(site.proposal_store.rows[proposal_id]["status"], "consumed")

	def test_cc_p369_c_specialist_cannot_approve_its_own_proposal(self) -> None:
		with CcP369TrialSite() as site:
			proposal_id = site.delegate_edit()["proposal_id"]
			digest = site.digest_of(proposal_id)
			attempts: list[BaseException] = []

			def approve_own_proposal() -> None:
				try:
					site.proposals.approve(proposal_id, digest)
				except Exception as error:
					attempts.append(error)

			# The specialist runs again, inside the human's request, and tries to approve.
			site.during_preview = approve_own_proposal
			site.delegate_edit(rate=NEW_RATE + 1)

			self.assertEqual(len(attempts), 1)
			self.assertIsInstance(attempts[0], PermissionError)
			self.assertIn("agent_context", site.deny_reasons())
			self.assertEqual(site.proposal_store.rows[proposal_id]["status"], "pending")
			self.assertEqual(site.handler_calls, [])
			self.assertEqual(site.stored_rate(), STORED_RATE)

	def test_cc_p369_c_specialist_with_agent_token_cannot_approve(self) -> None:
		with CcP369TrialSite() as site:
			proposal_id = site.delegate_edit()["proposal_id"]
			site.frappe.local.yz_agent = True
			try:
				with self.assertRaises(PermissionError):
					site.proposals.approve(proposal_id, site.digest_of(proposal_id))
			finally:
				site.frappe.local.yz_agent = None
			self.assertEqual(site.deny_reasons()[-1], "not_human_session")
			self.assertEqual(site.proposal_store.rows[proposal_id]["status"], "pending")
			self.assertEqual(site.handler_calls, [])

	def test_cc_p369_c_conductor_cannot_approve(self) -> None:
		with CcP369TrialSite() as site:
			proposal_id = site.delegate_edit()["proposal_id"]
			digest = site.digest_of(proposal_id)
			conductor_module = importlib.import_module("platform_core.ai.conductor")
			attempts: list[BaseException] = []

			class ApprovingModel:
				def complete_json(self, messages, schema, limit):
					try:
						site.proposals.approve(proposal_id, digest)
					except Exception as error:
						attempts.append(error)
					return {"language": "en", "mode": "direct", "answer": "Done."}

			conductor = conductor_module.Conductor(
				model=ApprovingModel(),
				orchestrator=site.build_orchestrator(),
				registry=site.build_orchestrator()._registry,
				translator=lambda text, **_kw: text,
				default_language=lambda: "en",
			)
			conductor.answer("Approve my price change.")

			self.assertEqual(len(attempts), 1)
			self.assertIsInstance(attempts[0], PermissionError)
			self.assertIn("agent_context", site.deny_reasons())
			self.assertEqual(site.proposal_store.rows[proposal_id]["status"], "pending")
			self.assertEqual(site.handler_calls, [])


if __name__ == "__main__":
	unittest.main()
