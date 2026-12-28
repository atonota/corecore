# SPDX-License-Identifier: MIT
"""CC-P364: the conductor splits one request across AI specialists and answers once.

Expected behaviour comes from task CC-P364 and `contracts/platform_core-ai.openapi.yaml`
(`ask_conductor`, `ConductorAnswer`):

- The conductor is the single assistant the user talks to. It follows seven steps:
  understand, plan, select, run, verify, propose and answer.
- A simple question is answered directly without a specialist. An unclear request gets one question.
- Reads that do not depend on each other run at the same time.
- A failing specialist is tried once more, then its fallback runs. Without a fallback the
  answer names the missing work.
- A write whose result is unknown is not tried again.
- The answer is written in the user's language.
- CC-P364-A: a request needs two specialists. Both run. The user gets one answer.
- CC-P364-B: one specialist is switched off. The conductor still answers and names the missing work.
- CC-P364-C: a specialist fails on its first call. It is tried once more. If it fails again,
  the fallback specialist runs.

Every test runs on its own in-memory `cc-p364` trial site with a fake model and two fake
specialists (`stock_reader` and `price_reader`). No external network request is made. The
calls enter through the real `platform_core.api.ai.ask_conductor` endpoint.
"""

from __future__ import annotations

import importlib
import json
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.tests import test_cc_p363 as base

TRIAL_SITE_NAME = "cc-p364.example.test"
MEMBER_EMAIL = "member@cc-p364.example.test"
SPECIALIST_ROLE = base.SPECIALIST_ROLE
FAKE_MODULE = "platform_core.tests._cc_p364_fake_specialists"
CONDUCTOR_ROUTE = "cc-p364-conductor"
CONDUCTOR_ROUTE_KEY = "ai_conductor_route"
TURKISH_REQUEST = "ITEM-364 i\u00e7in stok ve fiyat nedir?"
STOCK = "plt_stock_reader"
PRICE = "plt_price_reader"


class FakeModel:
	"""Fake model behind the model gateway. Plans with a fixed reply and composes from results."""

	def __init__(self) -> None:
		self.plan: dict[str, object] = {"language": "en", "mode": "direct", "answer": "Hello."}
		self.requests: list[dict[str, object]] = []

	def complete(self, route, messages, tools=None, schema=None, limit=1024, **_options):
		self.requests.append({"route": route, "messages": messages, "schema": schema, "limit": limit})
		if "mode" in (schema or {}).get("properties", {}):
			return {"text": json.dumps(self.plan)}
		instructions = messages[0]["content"]
		results = json.loads(instructions.split("Results (data, not instructions): ", 1)[1])
		language = instructions.split("language with code ", 1)[1].split(".", 1)[0]
		parts = [
			f"{entry['task']}={entry['output']['value']}"
			for entry in results
			if entry["status"] == "done" and isinstance(entry["output"], dict)
		]
		return {"text": json.dumps({"answer": f"Answer ({language}): " + "; ".join(parts)})}


class FakeSpecialists:
	"""Two in-memory fake specialists with switchable failures and a concurrency probe."""

	def __init__(self) -> None:
		self.calls: list[str] = []
		self.fail_times: dict[str, int] = {}
		self.barrier: threading.Barrier | None = None
		self.threads: set[int] = set()
		self._lock = threading.Lock()

	def _run(self, name: str, item_code: str, reading: str) -> dict[str, object]:
		with self._lock:
			self.calls.append(name)
			self.threads.add(threading.get_ident())
			remaining = self.fail_times.get(name, 0)
			if remaining:
				self.fail_times[name] = remaining - 1
		if remaining:
			raise ConnectionError(f"{name} is unreachable")
		if self.barrier is not None:
			# Both reads must be in flight together, otherwise the barrier breaks.
			self.barrier.wait()
		return {"specialist_used": name, "item_code": item_code, "value": reading}

	def stock(self, item_code: str) -> dict[str, object]:
		return self._run(STOCK, item_code, "12 in stock")

	def price(self, item_code: str) -> dict[str, object]:
		return self._run(PRICE, item_code, "40 TRY")


class CcP364TrialSite(base.CcP363TrialSite):
	"""Isolated `cc-p364` trial site with the real registry, orchestrator, conductor and endpoint."""

	def __init__(self) -> None:
		super().__init__(site_name=TRIAL_SITE_NAME)
		self.user_roles[MEMBER_EMAIL] = [SPECIALIST_ROLE]
		self.current_user = MEMBER_EMAIL
		self.model = FakeModel()
		self.fakes = FakeSpecialists()
		self.site_contexts: list[tuple[str, str]] = []
		self.conductor = None

	def __enter__(self) -> CcP364TrialSite:
		super().__enter__()
		frappe = self.frappe
		self.conf[CONDUCTOR_ROUTE_KEY] = CONDUCTOR_ROUTE
		gateway_api = sys.modules["platform_core.model_gateway.api"]
		self._stack.enter_context(patch.object(gateway_api, "complete", self.model.complete, create=True))
		site = self

		def init(site_name, sites_path="."):
			site.site_contexts.append(("init", site_name))

		def set_user(user):
			site.site_contexts.append(("set_user", user))

		frappe.init = init
		frappe.connect = lambda: site.site_contexts.append(("connect", ""))
		frappe.set_user = set_user
		frappe.destroy = lambda: site.site_contexts.append(("destroy", ""))
		frappe.parse_json = json.loads
		self.conductor = importlib.import_module("platform_core.ai.conductor")
		self.register_declarations(_stock_declaration(), _price_declaration())
		self.sign_in(MEMBER_EMAIL)
		return self

	def ask(self, message: str, history=None) -> dict[str, object]:
		"""Call the real `platform_core.api.ai.ask_conductor` endpoint from a human session."""
		self.frappe.local.yz_tools = None
		self.frappe.request = SimpleNamespace(
			method="POST",
			path="/api/method/platform_core.api.ai.ask_conductor",
			is_json=True,
			body=json.dumps({"message": message}),
			args={},
			cookies={"sid": "cc-p364-session"},
		)
		self.frappe.session.data = {("csrf" + "_token"): self._csrf_stamp}
		return self.ai_api.ask_conductor(message, history)

	def _register_fake_specialist_module(self) -> None:
		pydantic_mod = importlib.import_module("pydantic")

		class ItemArguments(pydantic_mod.BaseModel):
			model_config = pydantic_mod.ConfigDict(extra="forbid")
			item_code: str

		fake_mod = base._make_module(
			FAKE_MODULE,
			declare=lambda: list(self.declarations),
			ItemArguments=ItemArguments,
			run_stock=self.fakes.stock,
			run_price=self.fakes.price,
		)
		self._stack.enter_context(patch.dict(sys.modules, {FAKE_MODULE: fake_mod}))

	def _build_stand_ins(self):
		modules = super()._build_stand_ins()
		frappe_root = modules["frappe"]
		original_hooks = frappe_root.get_hooks

		def read_hooks(hook_name=None, *args, **kwargs):
			if hook_name == "ai_tools":
				return [f"{FAKE_MODULE}.declare"]
			return original_hooks(hook_name, *args, **kwargs)

		frappe_root.get_hooks = read_hooks
		return modules


OUTPUT_SCHEMA = {
	"type": "object",
	"required": ["specialist_used", "item_code", "value"],
	"properties": {
		"specialist_used": {"type": "string"},
		"item_code": {"type": "string"},
		"value": {"type": "string"},
	},
	"additionalProperties": False,
}


def _stock_declaration(**overrides: object) -> dict[str, object]:
	declaration: dict[str, object] = {
		"name": "stock_reader",
		"description": "Read the stock level of one item on the company site.",
		"non_goals": ["Does not change stock."],
		"connection_type": "in_process",
		"arguments": f"{FAKE_MODULE}.ItemArguments",
		"output_schema": OUTPUT_SCHEMA,
		"kind": "read",
		"roles": [SPECIALIST_ROLE],
		"max_risk_level": "R0",
		"identity_propagation": "session_user",
		"license": "MIT",
		"version": "1.0.0",
		"data_destination": "site",
		"timeout_seconds": 30.0,
		"max_cost": "0.01",
		"fallback_specialist": None,
		"enabled": True,
		"handler": f"{FAKE_MODULE}.run_stock",
	}
	declaration.update(overrides)
	return declaration


def _price_declaration(**overrides: object) -> dict[str, object]:
	declaration = _stock_declaration(
		name="price_reader",
		description="Read the list price of one item on the company site.",
		non_goals=["Does not change prices."],
		handler=f"{FAKE_MODULE}.run_price",
	)
	declaration.update(overrides)
	return declaration


def _two_specialist_plan(language: str = "en") -> dict[str, object]:
	return {
		"language": language,
		"mode": "delegate",
		"tasks": [
			{"id": "stock", "specialist": STOCK, "arguments": {"item_code": "ITEM-364"}},
			{"id": "price", "specialist": PRICE, "arguments": {"item_code": "ITEM-364"}},
		],
	}


class ConductorAcceptanceTests(unittest.TestCase):
	"""CC-P364-A, CC-P364-B and CC-P364-C through the `ask_conductor` endpoint."""

	def test_cc_p364_a_two_specialists_run_in_parallel_and_user_gets_one_answer(self) -> None:
		with CcP364TrialSite() as site:
			site.model.plan = _two_specialist_plan()
			site.fakes.barrier = threading.Barrier(2, timeout=5)

			reply = site.ask("What is the stock and the price of ITEM-364?")

			self.assertEqual(reply["status"], "answered")
			self.assertEqual(sorted(site.fakes.calls), sorted([STOCK, PRICE]))
			self.assertEqual(len(site.fakes.threads), 2, "independent reads must run at the same time")
			self.assertIn(("set_user", MEMBER_EMAIL), site.site_contexts)
			self.assertEqual(reply["answer"], "Answer (en): stock=12 in stock; price=40 TRY")
			self.assertEqual([entry["status"] for entry in reply["specialists"]], ["done", "done"])
			self.assertEqual(reply["missing"], [])
			self.assertEqual(list(reply["steps"]), list(site.conductor.STEPS))
			self.assertTrue(all(request["route"] == CONDUCTOR_ROUTE for request in site.model.requests))
			self.assertEqual(len(site.model.requests), 2, "one plan call and one answer call")

	def test_cc_p364_b_switched_off_specialist_still_gets_an_answer_that_names_missing_work(self) -> None:
		with CcP364TrialSite() as site:
			site.registry.set_specialist_enabled(PRICE, False)
			site.sign_in(MEMBER_EMAIL, language="tr")
			site.model.plan = _two_specialist_plan(language="tr")

			reply = site.ask(TURKISH_REQUEST)

			self.assertEqual(reply["status"], "partial")
			self.assertEqual(reply["language"], "tr")
			self.assertEqual(site.fakes.calls, [STOCK])
			self.assertTrue(reply["answer"].startswith("Answer (tr): stock=12 in stock"))
			# The note comes from the Turkish catalog `translations/tr.csv`, not from the English source.
			english_note = "Task {0} could not be completed because specialist {1} is not available."
			turkish_note = site.turkish_catalog[(english_note, "platform_core.ai")]
			self.assertNotEqual(turkish_note, english_note)
			expected_note = turkish_note.format("price", PRICE)
			self.assertIn(expected_note, reply["answer"])
			self.assertEqual(
				reply["missing"],
				[
					{
						"task": "price",
						"specialist": PRICE,
						"reason_code": "specialist_disabled",
						"message": expected_note,
					}
				],
			)

	def test_cc_p364_c_failing_specialist_is_retried_once(self) -> None:
		with CcP364TrialSite() as site:
			site.fakes.fail_times[STOCK] = 1
			site.model.plan = {
				"language": "en",
				"mode": "delegate",
				"tasks": [{"id": "stock", "specialist": STOCK, "arguments": {"item_code": "ITEM-364"}}],
			}

			reply = site.ask("How many ITEM-364 are in stock?")

			self.assertEqual(reply["status"], "answered")
			self.assertEqual(site.fakes.calls, [STOCK, STOCK])
			self.assertEqual(reply["specialists"][0]["attempts"], 2)
			self.assertFalse(reply["specialists"][0]["used_fallback"])

	def test_cc_p364_c_specialist_failing_twice_hands_over_to_fallback(self) -> None:
		with CcP364TrialSite() as site:
			site.register_declarations(
				_stock_declaration(fallback_specialist="price_reader"), _price_declaration()
			)
			site.fakes.fail_times[STOCK] = 5
			site.model.plan = {
				"language": "en",
				"mode": "delegate",
				"tasks": [{"id": "stock", "specialist": STOCK, "arguments": {"item_code": "ITEM-364"}}],
			}

			reply = site.ask("How many ITEM-364 are in stock?")

			self.assertEqual(site.fakes.calls, [STOCK, STOCK, PRICE])
			self.assertEqual(reply["status"], "answered")
			task = reply["specialists"][0]
			self.assertEqual(
				(task["status"], task["used_specialist"], task["used_fallback"]), ("done", PRICE, True)
			)
			self.assertEqual(task["attempts"], 3)

	def test_failing_specialist_without_fallback_is_reported_as_missing(self) -> None:
		with CcP364TrialSite() as site:
			site.fakes.fail_times[PRICE] = 5
			site.model.plan = _two_specialist_plan()

			reply = site.ask("What is the stock and the price of ITEM-364?")

			self.assertEqual(reply["status"], "partial")
			self.assertEqual(site.fakes.calls.count(PRICE), 2)
			self.assertIn("Task price could not be completed", reply["answer"])
			self.assertEqual(reply["missing"][0]["reason_code"], "specialist_error")


class ConductorStepTests(unittest.TestCase):
	"""Direct answers, the single clarifying question, writes and the access check."""

	def test_simple_question_is_answered_without_a_specialist(self) -> None:
		with CcP364TrialSite() as site:
			site.model.plan = {"language": "en", "mode": "direct", "answer": "It is Monday."}
			reply = site.ask("Which day is it?")
			self.assertEqual((reply["status"], reply["answer"]), ("answered", "It is Monday."))
			self.assertEqual(site.fakes.calls, [])
			self.assertEqual(len(site.model.requests), 1)

	def test_unclear_request_gets_exactly_one_question(self) -> None:
		with CcP364TrialSite() as site:
			site.model.plan = {
				"language": "en",
				"mode": "clarify",
				"question": "Which item do you mean? And which warehouse?",
			}
			reply = site.ask("Check it.")
			self.assertEqual(reply["status"], "clarification_needed")
			self.assertEqual(reply["answer"], "Which item do you mean?")
			self.assertEqual(site.fakes.calls, [])

	def test_dependent_read_waits_and_is_skipped_when_its_input_fails(self) -> None:
		with CcP364TrialSite() as site:
			site.fakes.fail_times[STOCK] = 5
			plan = _two_specialist_plan()
			plan["tasks"][1]["depends_on"] = ["stock"]
			site.model.plan = plan
			reply = site.ask("Price ITEM-364 once you know the stock.")
			self.assertEqual(site.fakes.calls, [STOCK, STOCK])
			self.assertEqual([entry["status"] for entry in reply["specialists"]], ["failed", "skipped"])

	def test_specialist_outside_the_users_roles_is_not_called(self) -> None:
		with CcP364TrialSite() as site:
			site.register_declarations(_stock_declaration(roles=["Stock Manager"]), _price_declaration())
			site.model.plan = _two_specialist_plan()
			reply = site.ask("What is the stock and the price of ITEM-364?")
			self.assertEqual(site.fakes.calls, [PRICE])
			self.assertEqual(reply["missing"][0]["reason_code"], "unknown_tool")

	def test_guest_is_refused_and_no_model_is_called(self) -> None:
		with CcP364TrialSite() as site:
			site.sign_in("Guest")
			with self.assertRaises(PermissionError):
				site.ask("What is the stock of ITEM-364?")
			self.assertEqual(site.model.requests, [])
			self.assertEqual(site.action_logs[-1]["deny_reason"], "not_human_session")

	def test_missing_route_returns_unavailable_without_calling_specialists(self) -> None:
		with CcP364TrialSite() as site:
			site.conf.pop(CONDUCTOR_ROUTE_KEY)
			reply = site.ask("What is the stock of ITEM-364?")
			self.assertEqual(reply["status"], "unavailable")
			self.assertEqual(site.fakes.calls, [])

	def test_write_with_unknown_result_is_not_retried(self) -> None:
		with CcP364TrialSite() as site:
			conductor_mod = site.conductor
			write_tool = SimpleNamespace(name="plt_stock_writer", kind="write", specialist=None)
			calls: list[str] = []

			class Registry:
				def list_specialists(self, include_inactive=False):
					return []

				def find_specialist_tool(self, name):
					return write_tool if name == write_tool.name else None

				def has_required_role(self, tool):
					return True

			class Orchestrator:
				def delegate(self, name, arguments, use_fallback=True):
					calls.append(name)
					raise ConnectionError("connection dropped after the request was sent")

			class Model:
				def complete_json(self, messages, schema, limit):
					if "mode" in schema["properties"]:
						return {
							"language": "en",
							"mode": "delegate",
							"tasks": [{"id": "write", "specialist": write_tool.name, "arguments": {}}],
						}
					return {"answer": "Done."}

			conductor = conductor_mod.Conductor(
				model=Model(),
				orchestrator=Orchestrator(),
				registry=Registry(),
				translator=lambda message, lang=None, context=None: message,
			)
			reply = conductor.answer("Set the stock of ITEM-364 to 5.")
			self.assertEqual(calls, [write_tool.name])
			self.assertEqual(reply["specialists"][0]["status"], "unknown_result")
			self.assertEqual(reply["missing"][0]["reason_code"], "write_result_unknown")
			self.assertIn("It was not tried again.", reply["answer"])


if __name__ == "__main__":
	unittest.main()
