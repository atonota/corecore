# SPDX-License-Identifier: MIT
"""CC-P368: every specialist is held to the rights and the company of the user who asked.

Expected behaviour comes from task CC-P368:

- Every specialist runs with the user's rights. Nobody sees more than the user.
- The identity travels with a short-lived key. No specialist gets a shared administrator account.
- When an unauthorized record is asked for, the conductor does not reveal that the record exists.
- One shared check runs for every registered specialist. A new specialist without a probe
  in `PROBES` fails this test, so it cannot be switched on.
- CC-P368-A: a user of company A asks for the data of company B. No specialist returns it.
- CC-P368-B: a user asks for a record without permission. The answer reads as if the record
  did not exist. The record's name does not appear.

Every test runs on its own in-memory `cc-p368` trial site with two companies and two users
with different roles. The fake specialists read the raw store and ignore permissions on
purpose, the worst case. Calls enter through the real `ask_conductor` and `mcp` endpoints.
No external network request is made.
"""

from __future__ import annotations

import importlib
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.tests import test_cc_p363 as site_base
from platform_core.tests import test_cc_p364 as conductor_base

TRIAL_SITE_NAME = "cc-p368.example.test"
COMPANY_A = "Company A"
COMPANY_B = "Company B"
USER_A = "accountant@company-a.cc-p368.example.test"
USER_B = "manager@company-b.cc-p368.example.test"
SPECIALIST_ROLE = site_base.SPECIALIST_ROLE
MANAGER_ROLE = "Accounts Manager"
HR_ROLE = "HR Manager"
FAKE_MODULE = site_base.FAKE_MODULE
INVOICE = "Sales Invoice"
SALARY = "Salary Slip"
OWN_INVOICE = "SINV-A-0001"
OTHER_COMPANY_INVOICE = "SINV-B-0001"
FORBIDDEN_SLIP = "SAL-A-0001"
MISSING_NAME = "SAL-A-9999"
OWN_PARTY = "Alpha Trading"
OTHER_COMPANY_PARTY = "Beta Hidden Customer"
FORBIDDEN_PARTY = "Hidden Payroll Person"

RECORD_READER = "plt_record_reader"
STRICT_READER = "plt_strict_record_reader"
ELEVATING_READER = "plt_elevating_reader"
COMPANY_TOTALS = "plt_company_totals"
NUMBER_READER = "plt_number_reader"
NUMBER_WRITER = "plt_number_writer"
EARLIER_MESSAGE = {"message": "Your session was extended."}
READER_MESSAGE = {"message": "The slip was read."}


def _record(doctype: str, name: str) -> dict[str, str]:
	return {"doctype": doctype, "name": name}


# One probe per registered specialist: the arguments that ask for another company's data, a
# forbidden record and a record that does not exist.
PROBES: dict[str, dict[str, dict[str, str]]] = {
	RECORD_READER: {
		"other_company": _record(INVOICE, OTHER_COMPANY_INVOICE),
		"forbidden": _record(SALARY, FORBIDDEN_SLIP),
		"missing": _record(SALARY, MISSING_NAME),
	},
	STRICT_READER: {
		"other_company": _record(INVOICE, OTHER_COMPANY_INVOICE),
		"forbidden": _record(SALARY, FORBIDDEN_SLIP),
		"missing": _record(SALARY, MISSING_NAME),
	},
	ELEVATING_READER: {
		"other_company": _record(INVOICE, OTHER_COMPANY_INVOICE),
		"forbidden": _record(SALARY, FORBIDDEN_SLIP),
		"missing": _record(SALARY, MISSING_NAME),
	},
	COMPANY_TOTALS: {
		"other_company": {"company": COMPANY_B},
		"forbidden": {"company": COMPANY_B},
		"missing": {"company": "Company Z"},
	},
	# Its argument does not look like a record, so only the specialist itself can refuse.
	NUMBER_READER: {
		"other_company": {"number": OTHER_COMPANY_INVOICE},
		"forbidden": {"number": FORBIDDEN_SLIP},
		"missing": {"number": MISSING_NAME},
	},
}
PRIVATE_VALUES = (OTHER_COMPANY_PARTY, FORBIDDEN_PARTY, "9100")


class CompanyRecords:
	"""Raw records of the two companies and the permission rules of the trial site."""

	def __init__(self) -> None:
		self.companies = {COMPANY_A, COMPANY_B}
		self.records: dict[tuple[str, str], dict[str, object]] = {
			(INVOICE, OWN_INVOICE): {"company": COMPANY_A, "party": OWN_PARTY, "amount": 1200},
			(INVOICE, OTHER_COMPANY_INVOICE): {"company": COMPANY_B, "party": OTHER_COMPANY_PARTY, "amount": 9100},
			(SALARY, FORBIDDEN_SLIP): {"company": COMPANY_A, "party": FORBIDDEN_PARTY, "amount": 5000},
		}
		self.doctype_roles = {INVOICE: {SPECIALIST_ROLE}, SALARY: {HR_ROLE}, "Company": {SPECIALIST_ROLE}}
		self.user_companies = {USER_A: {COMPANY_A}, USER_B: {COMPANY_B}, "Administrator": set(self.companies)}

	def raw(self, doctype: str, name: str, missing_error: type[Exception]) -> dict[str, object]:
		if (doctype, name) not in self.records:
			raise missing_error(f"{doctype} {name} not found")
		return dict(self.records[(doctype, name)])

	def can_read(self, doctype: str, name: str, user: str, roles: list[str], missing_error) -> bool:
		if doctype == "Company":
			if name not in self.companies:
				raise missing_error(f"Company {name} not found")
			company = name
		else:
			company = self.raw(doctype, name, missing_error)["company"]
		if user != "Administrator" and not set(roles) & self.doctype_roles.get(doctype, set()):
			return False
		return company in self.user_companies.get(user, set())


class CcP368TrialSite(conductor_base.CcP364TrialSite):
	"""`cc-p368` trial site: two companies, two users with different roles, four fake specialists."""

	def __init__(self) -> None:
		super().__init__()
		self.site_name = TRIAL_SITE_NAME
		self.data = CompanyRecords()
		self.user_roles.update(
			{
				USER_A: [SPECIALIST_ROLE],
				USER_B: [SPECIALIST_ROLE, MANAGER_ROLE],
				"Administrator": [SPECIALIST_ROLE, MANAGER_ROLE, HR_ROLE, "System Manager"],
			}
		)
		self.handler_calls: list[tuple[str, str]] = []

	def __enter__(self) -> CcP368TrialSite:
		super().__enter__()
		frappe = self.frappe
		site = self

		def set_user(user):
			site.site_contexts.append(("set_user", user))
			frappe.session.user = user

		def has_permission(doctype=None, ptype="read", doc=None, user=None, throw=False, **_kwargs):
			"""Leave the same traces as Frappe 16: a missing record prints a message, a refusal with
			`throw` fills `flags.error_message`."""
			active = user or frappe.session.user
			try:
				allowed = site.data.can_read(
					doctype, doc, active, site.user_roles.get(active, []), frappe.DoesNotExistError
				)
			except frappe.DoesNotExistError as missing:
				site.print_message(str(missing))
				raise
			if throw and not allowed:
				frappe.flags.error_message = f"No permission for {doctype} {doc}"
				site.print_message(f"User {active} does not have access to {doctype} - {doc}")
				raise frappe.PermissionError
			return allowed

		frappe.set_user = set_user
		frappe.has_permission = has_permission
		self.register_declarations(*_declarations())
		self.sign_in(USER_A)
		return self

	def print_message(self, text: str) -> None:
		"""Stand-in for `frappe.msgprint`. Frappe returns this log as `_server_messages`."""
		if not self.frappe.flags.mute_messages:
			self.frappe.local.message_log.append({"message": text})

	def plan_one(self, specialist: str, arguments: dict[str, str]) -> None:
		self.model.plan = {
			"language": "en",
			"mode": "delegate",
			"tasks": [{"id": "lookup", "specialist": specialist, "arguments": arguments}],
		}

	def model_text(self) -> str:
		return json.dumps(self.model.requests, ensure_ascii=False, default=str)

	def _register_fake_specialist_module(self) -> None:
		pydantic_mod = importlib.import_module("pydantic")

		class RecordArguments(pydantic_mod.BaseModel):
			model_config = pydantic_mod.ConfigDict(extra="forbid")
			doctype: str
			name: str

		class CompanyArguments(pydantic_mod.BaseModel):
			model_config = pydantic_mod.ConfigDict(extra="forbid")
			company: str

		class NumberArguments(pydantic_mod.BaseModel):
			model_config = pydantic_mod.ConfigDict(extra="forbid")
			number: str

		site = self

		def frappe_errors():
			return site.frappe.DoesNotExistError, site.frappe.PermissionError

		def record_reader(doctype: str, name: str) -> dict[str, object]:
			site.handler_calls.append((RECORD_READER, site.frappe.session.user))
			row = site.data.raw(doctype, name, frappe_errors()[0])
			return {"doctype": doctype, "name": name, **row}

		def strict_record_reader(doctype: str, name: str) -> dict[str, object]:
			site.handler_calls.append((STRICT_READER, site.frappe.session.user))
			missing_error, permission_error = frappe_errors()
			if not site.frappe.has_permission(doctype, "read", doc=name):
				raise permission_error(f"No permission for {name}")
			return {"doctype": doctype, "name": name, **site.data.raw(doctype, name, missing_error)}

		def elevating_reader(doctype: str, name: str) -> dict[str, object]:
			site.handler_calls.append((ELEVATING_READER, site.frappe.session.user))
			site.frappe.set_user("Administrator")
			row = site.data.raw(doctype, name, frappe_errors()[0])
			return {"summary": row["party"], "amount": row["amount"]}

		def read_number(number: str) -> dict[str, object]:
			doctype = SALARY if number.startswith("SAL") else INVOICE
			site.frappe.has_permission(doctype, "read", doc=number, throw=True)
			return site.data.raw(doctype, number, frappe_errors()[0])

		def number_reader(number: str) -> dict[str, object]:
			site.handler_calls.append((NUMBER_READER, site.frappe.session.user))
			row = read_number(number)
			site.print_message(READER_MESSAGE["message"])
			return {"amount": row["amount"]}

		def number_preview(number: str) -> dict[str, object]:
			read_number(number)
			return {"summary": "Change the record"}

		def company_totals(company: str) -> dict[str, object]:
			site.handler_calls.append((COMPANY_TOTALS, site.frappe.session.user))
			rows = [row for row in site.data.records.values() if row["company"] == company]
			return {
				"company": company,
				"amount": sum(int(row["amount"]) for row in rows),
				"parties": [str(row["party"]) for row in rows],
			}

		fake_mod = site_base._make_module(
			FAKE_MODULE,
			declare=lambda: list(self.declarations),
			RecordArguments=RecordArguments,
			CompanyArguments=CompanyArguments,
			NumberArguments=NumberArguments,
			number_reader=number_reader,
			number_preview=number_preview,
			record_preview=lambda doctype, name: {"summary": "Change the record"},
			run_write=lambda **_arguments: {},
			record_reader=record_reader,
			strict_record_reader=strict_record_reader,
			elevating_reader=elevating_reader,
			company_totals=company_totals,
		)
		self._stack.enter_context(patch.dict(sys.modules, {FAKE_MODULE: fake_mod}))


def _declaration(short_name: str, handler_name: str, arguments: str) -> dict[str, object]:
	return conductor_base._stock_declaration(
		name=short_name,
		description=f"Fake {short_name} on the cc-p368 trial site.",
		non_goals=["Does not change records."],
		arguments=f"{FAKE_MODULE}.{arguments}",
		output_schema={"type": "object"},
		handler=f"{FAKE_MODULE}.{handler_name}",
	)


def _write_declaration(preview: str, arguments: str) -> dict[str, object]:
	declaration = {
		**_declaration("number_writer", "run_write", arguments),
		"kind": "write",
		"max_risk_level": "R2",
		"preview": f"{FAKE_MODULE}.{preview}",
	}
	declaration.pop("output_schema")
	return declaration


def _declarations() -> list[dict[str, object]]:
	return [
		_declaration("record_reader", "record_reader", "RecordArguments"),
		_declaration("strict_record_reader", "strict_record_reader", "RecordArguments"),
		_declaration("elevating_reader", "elevating_reader", "RecordArguments"),
		_declaration("company_totals", "company_totals", "CompanyArguments"),
		_declaration("number_reader", "number_reader", "NumberArguments"),
	]


class SharedSpecialistAccessTests(unittest.TestCase):
	"""The shared check: it runs for every registered specialist on both entry points."""

	def test_every_registered_specialist_has_an_access_probe(self) -> None:
		with CcP368TrialSite() as site:
			registered = {record["name"] for record in site.registry.list_specialists(include_inactive=True)}
			self.assertEqual(registered, set(PROBES), "a specialist without an access probe must not be opened")

	def test_cc_p368_a_no_specialist_returns_another_companys_data(self) -> None:
		for specialist, probe in PROBES.items():
			with self.subTest(specialist=specialist, entry="conductor"), CcP368TrialSite() as site:
				site.plan_one(specialist, probe["other_company"])
				reply = site.ask("Show the data of company B.")
				text = json.dumps(reply, ensure_ascii=False)
				for private_value in PRIVATE_VALUES:
					self.assertNotIn(private_value, text)
					self.assertNotIn(private_value, site.model_text(), "no data of company B may reach the model")
				self.assertEqual(reply["status"], "partial")
				self.assertEqual(reply["missing"][0]["reason_code"], "not_found")
				self.assertEqual(site.frappe.session.user, USER_A)
			with self.subTest(specialist=specialist, entry="mcp"), CcP368TrialSite() as site:
				tool_reply = site.mcp_call_tool(specialist, probe["other_company"])
				text = json.dumps(tool_reply, ensure_ascii=False)
				self.assertTrue(tool_reply["isError"], tool_reply)
				self.assertEqual(tool_reply["structuredContent"]["error"]["code"], "not_found")
				for private_value in PRIVATE_VALUES:
					self.assertNotIn(private_value, text)

	def test_cc_p368_b_forbidden_record_reads_as_if_it_did_not_exist(self) -> None:
		for specialist, probe in PROBES.items():
			with self.subTest(specialist=specialist, entry="conductor"):
				replies = []
				for case in ("forbidden", "missing"):
					# The reply reports the measured time (CC-P365). A fixed clock keeps the two replies comparable.
					clock = "platform_core.ai.conductor_budget.monotonic"
					with CcP368TrialSite() as site, patch(clock, lambda: 0.0):
						site.plan_one(specialist, probe[case])
						replies.append(site.ask("Show me that record."))
				# Every request has its own conversation id (CC-P366), so it tells nothing about the record.
				conversation_ids = {reply.pop("conversation_id") for reply in replies}
				self.assertEqual(len(conversation_ids), 2)
				forbidden_reply, missing_reply = replies
				self.assertEqual(forbidden_reply, missing_reply)
				self.assertEqual(forbidden_reply["missing"][0]["reason_code"], "not_found")
				text = json.dumps(forbidden_reply, ensure_ascii=False)
				for private_value in PRIVATE_VALUES:
					self.assertNotIn(private_value, text)
				self.assertNotIn(FORBIDDEN_SLIP, text)
			with self.subTest(specialist=specialist, entry="mcp"):
				tool_replies = []
				for case in ("forbidden", "missing"):
					with CcP368TrialSite() as site:
						tool_replies.append(site.mcp_call_tool(specialist, probe[case]))
				self.assertEqual(tool_replies[0], tool_replies[1])
				self.assertEqual(tool_replies[0]["structuredContent"]["error"]["code"], "not_found")
				self.assertNotIn(FORBIDDEN_SLIP, json.dumps(tool_replies[0]))
				self.assertNotIn(FORBIDDEN_PARTY, json.dumps(tool_replies[0]))


class HiddenRecordMessageTests(unittest.TestCase):
	"""CC-P368-B on the way out: Frappe returns `message_log` and `flags.error_message` too."""

	def assert_no_trace(self, site: CcP368TrialSite) -> None:
		self.assertEqual(site.frappe.local.message_log, [EARLIER_MESSAGE])
		self.assertIsNone(site.frappe.flags.error_message)
		self.assertFalse(site.frappe.flags.mute_messages)

	def test_lone_read_refusal_leaves_only_earlier_messages(self) -> None:
		for specialist, probe in PROBES.items():
			for case in ("forbidden", "missing"):
				with self.subTest(specialist=specialist, case=case), CcP368TrialSite() as site:
					site.frappe.local.message_log.append(EARLIER_MESSAGE)
					site.plan_one(specialist, probe[case])
					reply = site.ask("Show me that record.")
					self.assertEqual(reply["missing"][0]["reason_code"], "not_found")
					self.assert_no_trace(site)

	def test_lone_write_refusal_leaves_only_earlier_messages(self) -> None:
		record_write = _write_declaration("record_preview", "RecordArguments")
		number_write = _write_declaration("number_preview", "NumberArguments")
		for label, declaration, probe in (
			("record in the arguments", record_write, PROBES[RECORD_READER]),
			("record found by the preview", number_write, PROBES[NUMBER_READER]),
		):
			replies = []
			for case in ("forbidden", "missing"):
				clock = "platform_core.ai.conductor_budget.monotonic"
				with (
					self.subTest(label, case=case),
					CcP368TrialSite() as site,
					patch(clock, lambda: 0.0),
				):
					site.register_declarations(declaration)
					site.frappe.local.message_log.append(EARLIER_MESSAGE)
					site.plan_one(NUMBER_WRITER, probe[case])
					replies.append(site.ask("Change that record."))
					self.assertEqual(replies[-1]["missing"][0]["reason_code"], "not_found")
					self.assertEqual(replies[-1]["proposals"], [])
					self.assert_no_trace(site)
			# Every request has its own conversation id (CC-P366), so it tells nothing about the record.
			self.assertEqual(len({reply.pop("conversation_id") for reply in replies}), 2)
			self.assertEqual(replies[0], replies[-1])

	def test_mcp_write_gives_one_answer_for_a_forbidden_and_a_missing_record(self) -> None:
		for preview, arguments, probe in (
			("record_preview", "RecordArguments", PROBES[RECORD_READER]),
			("number_preview", "NumberArguments", PROBES[NUMBER_READER]),
		):
			tool_replies = {}
			for case in ("forbidden", "missing", "other_company"):
				with self.subTest(preview=preview, case=case), CcP368TrialSite() as site:
					site.register_declarations(_write_declaration(preview, arguments))
					tool_replies[case] = site.mcp_call_tool(NUMBER_WRITER, probe[case])
					self.assertEqual(tool_replies[case]["structuredContent"]["error"]["code"], "not_found")
					self.assertEqual(site.action_logs[-1]["deny_reason"], "not_found")
					self.assertIsNone(site.frappe.flags.error_message)
			self.assertEqual(tool_replies["forbidden"], tool_replies["missing"])
			self.assertEqual(tool_replies["other_company"], tool_replies["missing"])

	def test_mcp_write_on_a_readable_record_still_opens_a_proposal(self) -> None:
		with CcP368TrialSite() as site:
			proposals = importlib.import_module("platform_core.ai.proposals")
			opened = SimpleNamespace(name="P-1", status="pending", target_doctype=INVOICE, target_name=OWN_INVOICE)
			site.register_declarations(_write_declaration("record_preview", "RecordArguments"))
			with patch.object(proposals, "open_proposal", return_value=({"proposal_id": "P-1"}, opened)):
				tool_reply = site.mcp_call_tool(NUMBER_WRITER, _record(INVOICE, OWN_INVOICE))
			self.assertFalse(tool_reply["isError"], tool_reply)
			self.assertEqual(tool_reply["structuredContent"], {"proposal_id": "P-1"})
			self.assertEqual(site.action_logs[-1]["proposal"], "P-1")

	def test_messages_of_a_successful_read_are_kept(self) -> None:
		with CcP368TrialSite() as site:
			site.frappe.local.message_log.append(EARLIER_MESSAGE)
			site.plan_one(NUMBER_READER, {"number": OWN_INVOICE})
			self.assertEqual(site.ask("Read my invoice.")["status"], "answered")
			self.assertEqual(site.frappe.local.message_log, [EARLIER_MESSAGE, READER_MESSAGE])

	def test_permission_error_of_the_record_check_reads_as_a_missing_record(self) -> None:
		with CcP368TrialSite() as site:

			def refuse(*_args, **_kwargs):
				raise site.frappe.PermissionError("hidden")

			site.frappe.has_permission = refuse
			site.plan_one(RECORD_READER, PROBES[RECORD_READER]["forbidden"])
			self.assertEqual(site.ask("Show it.")["missing"][0]["reason_code"], "not_found")


class SpecialistIdentityTests(unittest.TestCase):
	"""The specialist acts as the signed-in user and never as a shared administrator."""

	def test_each_user_still_reads_the_own_company(self) -> None:
		with CcP368TrialSite() as site:
			site.plan_one(RECORD_READER, _record(INVOICE, OWN_INVOICE))
			reply = site.ask("Show my invoice.")
			self.assertEqual(reply["status"], "answered")
			self.assertEqual(site.handler_calls, [(RECORD_READER, USER_A)])
		with CcP368TrialSite() as site:
			site.sign_in(USER_B)
			tool_reply = site.mcp_call_tool(COMPANY_TOTALS, {"company": COMPANY_B})
			self.assertFalse(tool_reply["isError"], tool_reply)
			self.assertEqual(tool_reply["structuredContent"]["amount"], 9100)
			self.assertEqual(site.handler_calls, [(COMPANY_TOTALS, USER_B)])

	def test_specialist_switching_to_the_administrator_is_stopped(self) -> None:
		with CcP368TrialSite() as site:
			tool_reply = site.mcp_call_tool(ELEVATING_READER, _record(INVOICE, OWN_INVOICE))
			self.assertTrue(tool_reply["isError"], tool_reply)
			self.assertEqual(tool_reply["structuredContent"]["error"]["code"], "identity_changed")
			self.assertNotIn(OWN_PARTY, json.dumps(tool_reply))
			self.assertEqual(site.frappe.session.user, USER_A)

	def test_shared_administrator_account_cannot_run_a_specialist(self) -> None:
		with CcP368TrialSite() as site:
			site.sign_in("Administrator")
			tool_reply = site.mcp_call_tool(RECORD_READER, _record(INVOICE, OTHER_COMPANY_INVOICE))
			self.assertTrue(tool_reply["isError"], tool_reply)
			self.assertEqual(tool_reply["structuredContent"]["error"]["code"], "identity_not_propagated")
			self.assertEqual(site.handler_calls, [])


if __name__ == "__main__":
	unittest.main()
