# SPDX-License-Identifier: MIT
"""CC-P365: every conductor request runs under a step, time and cost limit.

Expected behaviour comes from task CC-P365 and `contracts/platform_core-ai.openapi.yaml`
(`ask_conductor`, `ConductorAnswer`):

- The limits are read from the `ai_conductor_limits` site setting.
- When a limit is reached the work stops. The answer says why it stopped, what was done
  and what is left.
- CC-P365-A: the cost limit is reached at the second specialist. The third specialist is
  not called. The answer names the reason.
- CC-P365-B: the time limit is reached. The work stops. A write that was cut off is not
  tried again.

Every test runs on its own in-memory `cc-p365` trial site with a fake model and fake
specialists that report a cost. No external network request is made. The calls enter
through the real `platform_core.api.ai.ask_conductor` endpoint.
"""

from __future__ import annotations

import importlib
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.tests import test_cc_p363 as base
from platform_core.tests import test_cc_p364 as p364

TRIAL_SITE_NAME = "cc-p365.example.test"
MEMBER_EMAIL = "member@cc-p365.example.test"
LIMITS_KEY = "ai_conductor_limits"
STOCK = "plt_stock_reader"
PRICE = "plt_price_reader"
SUPPLIER = "plt_supplier_reader"
ORDER = "plt_order_writer"
NOTE = "plt_note_writer"
COST_LIMIT_NOTE = "Task {0} was not run because the request reached its cost limit."
TIME_LIMIT_NOTE = "Task {0} was not run because the request reached its time limit."
STEP_LIMIT_NOTE = "Task {0} was not run because the request reached its step limit."
UNFINISHED_NOTES = {
	"step_limit": "Task {0} was not completed because the request reached its step limit.",
	"time_limit": "Task {0} was not completed because the request reached its time limit.",
	"cost_limit": "Task {0} was not completed because the request reached its cost limit.",
}


class FakeClock:
	"""Monotonic clock of the trial site. Specialists move it forward."""

	def __init__(self) -> None:
		self.now = 1000.0

	def __call__(self) -> float:
		return self.now


class CostReportingSpecialists:
	"""Fake read and write specialists. Reads report a cost; writes open a proposal."""

	def __init__(self, clock: FakeClock) -> None:
		self.clock = clock
		self.calls: list[str] = []
		self.cost: dict[str, str] = {}
		self.seconds: dict[str, float] = {}
		self.cut_off_writes: set[str] = set()
		self.extra: dict[str, dict[str, object]] = {}
		self.refusal: Exception | None = None

	def _read(self, name: str, item_code: str, reading: str) -> dict[str, object]:
		self.calls.append(name)
		self.clock.now += self.seconds.get(name, 0.0)
		reply: dict[str, object] = {"specialist_used": name, "item_code": item_code, "value": reading}
		if name in self.cost:
			reply["_cost"] = self.cost[name]
		reply.update(self.extra.get(name, {}))
		return reply

	def stock(self, item_code: str) -> dict[str, object]:
		return self._read(STOCK, item_code, "12 in stock")

	def price(self, item_code: str) -> dict[str, object]:
		return self._read(PRICE, item_code, "40 TRY")

	def supplier(self, item_code: str) -> dict[str, object]:
		return self._read(SUPPLIER, item_code, "Example Supplier")

	def open_proposal(self, tool, validated_arguments):
		"""Stand-in for `platform_core.ai.proposals.open_proposal`."""
		self.calls.append(tool.name)
		self.clock.now += self.seconds.get(tool.name, 0.0)
		if self.refusal is not None:
			raise self.refusal
		if tool.name in self.cut_off_writes:
			raise TimeoutError("the write was cut off before its result came back")
		return {"proposal_id": f"proposal-{tool.name}", "preview": dict(validated_arguments)}, None


class CcP365TrialSite(p364.CcP364TrialSite):
	"""Isolated `cc-p365` trial site with the real registry, orchestrator, conductor and endpoint."""

	def __init__(self) -> None:
		super().__init__()
		self.site_name = TRIAL_SITE_NAME
		self.user_roles[MEMBER_EMAIL] = [base.SPECIALIST_ROLE]
		self.current_user = MEMBER_EMAIL
		self.clock = FakeClock()
		self.paid = CostReportingSpecialists(self.clock)

	def __enter__(self) -> CcP365TrialSite:
		super().__enter__()
		budget = importlib.import_module("platform_core.ai.conductor_budget")
		self._stack.enter_context(patch.object(budget, "monotonic", self.clock))
		proposals = importlib.import_module("platform_core.ai.proposals")
		self._stack.enter_context(patch.object(proposals, "open_proposal", self.paid.open_proposal))
		self.register_declarations(
			_read_declaration("stock_reader", "run_stock"),
			_read_declaration("price_reader", "run_price"),
			_read_declaration("supplier_reader", "run_supplier"),
			_write_declaration("order_writer"),
			_write_declaration("note_writer"),
		)
		self.sign_in(MEMBER_EMAIL)
		return self

	def _register_fake_specialist_module(self) -> None:
		pydantic_mod = importlib.import_module("pydantic")

		class ItemArguments(pydantic_mod.BaseModel):
			model_config = pydantic_mod.ConfigDict(extra="forbid")
			item_code: str

		fake_mod = base._make_module(
			p364.FAKE_MODULE,
			declare=lambda: list(self.declarations),
			ItemArguments=ItemArguments,
			run_stock=self.paid.stock,
			run_price=self.paid.price,
			run_supplier=self.paid.supplier,
			run_write=lambda item_code: {"item_code": item_code},
			preview_write=lambda item_code: {"item_code": item_code},
		)
		self._stack.enter_context(patch.dict(sys.modules, {p364.FAKE_MODULE: fake_mod}))


def _read_declaration(name: str, function_name: str) -> dict[str, object]:
	return p364._stock_declaration(
		name=name,
		description=f"Fake {name} of the cc-p365 trial site.",
		max_cost="0.30",
		handler=f"{p364.FAKE_MODULE}.{function_name}",
	)


def _write_declaration(name: str) -> dict[str, object]:
	declaration = p364._stock_declaration(
		name=name,
		description=f"Fake {name} of the cc-p365 trial site. It opens a proposal.",
		kind="write",
		max_risk_level="R2",
		handler=f"{p364.FAKE_MODULE}.run_write",
		preview=f"{p364.FAKE_MODULE}.preview_write",
	)
	declaration.pop("output_schema")
	return declaration


def _task(task_id: str, specialist: str, *depends_on: str) -> dict[str, object]:
	return {
		"id": task_id,
		"specialist": specialist,
		"arguments": {"item_code": "ITEM-365"},
		"depends_on": list(depends_on),
	}


class ConductorLimitAcceptanceTests(unittest.TestCase):
	"""CC-P365-A and CC-P365-B through the `ask_conductor` endpoint."""

	def test_cc_p365_a_cost_limit_reached_at_second_specialist_stops_third(self) -> None:
		with CcP365TrialSite() as site:
			site.conf[LIMITS_KEY] = {"max_steps": 12, "max_seconds": 60, "max_cost": "0.50"}
			site.paid.cost = {STOCK: "0.20", PRICE: "0.30", SUPPLIER: "0.10"}
			site.model.plan = {
				"language": "en",
				"mode": "delegate",
				"tasks": [_task("stock", STOCK), _task("price", PRICE), _task("supplier", SUPPLIER)],
			}

			reply = site.ask("Stock, price and supplier of ITEM-365?")

			self.assertEqual(site.paid.calls, [STOCK, PRICE], "the third specialist must not be called")
			self.assertEqual(reply["status"], "stopped")
			self.assertEqual(reply["stopped"]["reason_code"], "cost_limit")
			self.assertEqual(reply["stopped"]["done"], ["stock", "price"])
			self.assertEqual(reply["stopped"]["remaining"], ["supplier"])
			self.assertIn("The request stopped because it reached its cost limit.", reply["answer"])
			self.assertIn(COST_LIMIT_NOTE.format("supplier"), reply["answer"])
			self.assertIn("40 TRY", reply["answer"], "the user sees what was done")
			self.assertEqual(
				reply["budget"],
				{
					"limits": {"max_steps": 12, "max_seconds": 60.0, "max_cost": "0.50"},
					"used": {"steps": 2, "seconds": 0.0, "cost": "0.50"},
				},
			)
			self.assertEqual(reply["missing"][0]["reason_code"], "cost_limit")
			self.assertEqual(len(site.model.requests), 1, "no further model call after the stop")

	def test_cc_p365_b_time_limit_stops_work_and_cut_off_write_is_not_retried(self) -> None:
		with CcP365TrialSite() as site:
			site.conf[LIMITS_KEY] = {"max_steps": 12, "max_seconds": 30, "max_cost": "5"}
			site.paid.seconds = {STOCK: 10.0, ORDER: 25.0}
			site.paid.cut_off_writes = {ORDER}
			site.model.plan = {
				"language": "en",
				"mode": "delegate",
				"tasks": [
					_task("stock", STOCK),
					_task("order", ORDER, "stock"),
					_task("note", NOTE, "stock"),
					_task("price", PRICE, "order"),
				],
			}

			reply = site.ask("Order ITEM-365 when it is in stock and leave a note.")

			self.assertEqual(site.paid.calls, [STOCK, ORDER], "the cut-off write runs once")
			self.assertEqual(reply["status"], "stopped")
			self.assertEqual(reply["stopped"]["reason_code"], "time_limit")
			self.assertEqual(reply["stopped"]["done"], ["stock"])
			self.assertEqual(reply["stopped"]["remaining"], ["order", "note", "price"])
			statuses = {entry["task"]: entry for entry in reply["specialists"]}
			self.assertEqual(statuses["order"]["status"], "unknown_result")
			self.assertEqual(statuses["order"]["attempts"], 1)
			self.assertEqual(statuses["note"]["reason_code"], "time_limit")
			self.assertIn("The request stopped because it reached its time limit.", reply["answer"])
			self.assertIn("It was not tried again.", reply["answer"])
			self.assertIn(TIME_LIMIT_NOTE.format("note"), reply["answer"])
			self.assertEqual(reply["budget"]["used"]["seconds"], 35.0)
			self.assertEqual(reply["proposals"], [])


class SpentCostTests(unittest.TestCase):
	"""A call that ran has spent its cost, also when its reply is refused afterwards."""

	def _ask_stock(self, site: CcP365TrialSite) -> dict[str, object]:
		site.model.plan = {"language": "en", "mode": "delegate", "tasks": [_task("stock", STOCK)]}
		return site.ask("Stock of ITEM-365?")

	def test_reply_after_the_time_limit_counts_its_cost_and_stops_the_retry(self) -> None:
		with CcP365TrialSite() as site:
			site.conf[LIMITS_KEY] = {"max_cost": "0.20"}
			site.paid.cost = {STOCK: "0.20"}
			site.paid.seconds = {STOCK: 31.0}
			orchestrator = site.specialists.SpecialistOrchestrator(
				specialist_registry=site.registry.specialist_registry(),
				site_ai_guard=lambda: None,
				clock=site.clock,
			)
			with patch.object(site.registry, "specialist_orchestrator", lambda: orchestrator):
				reply = self._ask_stock(site)
			self.assertEqual(site.paid.calls, [STOCK], "the spent cost leaves nothing for a retry")
			self.assertEqual(reply["budget"]["used"]["cost"], "0.20")
			self.assertEqual(reply["stopped"]["reason_code"], "cost_limit")

	def _refuse_stock_as_hidden(self, site: CcP365TrialSite) -> None:
		site.paid.cost = {STOCK: "0.200", PRICE: "0.05"}
		site.paid.extra = {STOCK: {"company": "Hidden Company"}}
		site.frappe.has_permission = lambda *_args, **_kwargs: False

	def test_reply_refused_as_a_hidden_record_counts_its_cost(self) -> None:
		with CcP365TrialSite() as site:
			site.conf[LIMITS_KEY] = {"max_cost": "0.20"}
			self._refuse_stock_as_hidden(site)
			site.model.plan = {
				"language": "en",
				"mode": "delegate",
				"tasks": [_task("stock", STOCK), _task("price", PRICE)],
			}
			reply = site.ask("Stock and price of ITEM-365?")
			self.assertEqual(reply["missing"][0]["reason_code"], "not_found")
			self.assertEqual(site.paid.calls, [STOCK], "the spent cost leaves nothing for the next call")
			self.assertEqual(reply["stopped"]["reason_code"], "cost_limit")

	def test_reported_usage_does_not_tell_a_hidden_record_from_a_missing_one(self) -> None:
		with CcP365TrialSite() as site:
			self._refuse_stock_as_hidden(site)
			self.assertEqual(self._ask_stock(site)["budget"]["used"]["cost"], "0")
		with CcP365TrialSite() as site:
			self._refuse_stock_as_hidden(site)
			site.model.plan = {
				"language": "en",
				"mode": "delegate",
				"tasks": [_task("stock", STOCK), _task("price", PRICE)],
			}
			reply = site.ask("Stock and price of ITEM-365?")
			self.assertEqual(reply["budget"]["used"]["cost"], "0.05")

	def test_cost_above_the_specialist_limit_is_counted_once_per_call(self) -> None:
		with CcP365TrialSite() as site:
			site.paid.cost = {STOCK: "0.40"}
			reply = self._ask_stock(site)
			self.assertEqual(reply["missing"][0]["reason_code"], "specialist_cost_limit")
			self.assertEqual(site.paid.calls, [STOCK])
			self.assertEqual(reply["budget"]["used"]["cost"], "0.40")

	def test_invalid_cost_is_refused_and_not_counted(self) -> None:
		for invalid_cost in ("-1", "NaN", "free"):
			with self.subTest(cost=invalid_cost), CcP365TrialSite() as site:
				site.paid.cost = {STOCK: invalid_cost}
				reply = self._ask_stock(site)
				self.assertEqual(reply["missing"][0]["reason_code"], "invalid_specialist_output")
				self.assertEqual(reply["budget"]["used"]["cost"], "0")


class RefusalNoteTests(unittest.TestCase):
	"""The note of a refused task gives the real reason and no record data."""

	def test_each_refusal_code_has_its_own_note(self) -> None:
		notes = {
			"suspicious_instruction": "Task {0} was stopped because its input contained a suspicious instruction.",
			"invalid_arguments": "Task {0} was stopped because its input was not valid.",
			"identity_changed": "Task {0} was stopped because specialist {1} tried to act as another user.",
			"invalid_preview": "Task {0} was stopped because specialist {1} prepared an invalid preview.",
			"unresolved_unknown": "Task {0} was stopped because the result of an earlier action is unknown. A person must check that action first.",
		}
		for code, note in notes.items():
			with self.subTest(code=code), CcP365TrialSite() as site:
				errors = importlib.import_module("platform_core.ai.errors")
				site.paid.refusal = errors.ToolDenied(code, "Secret Record 42")
				site.model.plan = {"language": "en", "mode": "delegate", "tasks": [_task("order", ORDER)]}
				missing = site.ask("Order ITEM-365.")["missing"][0]
				self.assertEqual(missing["reason_code"], code)
				self.assertEqual(missing["message"], note.format("order", ORDER))
				turkish = site.turkish_catalog.get((note, "platform_core.ai"), note)
				self.assertNotEqual(turkish, note)
				self.assertEqual("{1}" in turkish, "{1}" in note)


class LimitNoteTests(unittest.TestCase):
	"""The note of a task and its reason code tell the same story."""

	def _ask_with_failing_stock(self, site: CcP365TrialSite) -> dict[str, dict[str, object]]:
		# An invalid reply is retried. The limit stops that second call.
		site.paid.extra = {STOCK: {"value": 5}}
		site.model.plan = {
			"language": "en",
			"mode": "delegate",
			"tasks": [_task("stock", STOCK), _task("price", PRICE, "stock"), _task("note", NOTE, "price")],
		}
		reply = site.ask("Stock, then price of ITEM-365?")
		self.assertEqual(site.paid.calls, [STOCK])
		self.assertEqual(reply["specialists"][0]["attempts"], 1)
		return {entry["task"]: entry for entry in reply["missing"]}

	def test_limit_that_stops_a_retry_is_named_for_the_task_and_its_dependents(self) -> None:
		for code, limits, not_run_note in (
			("step_limit", {"max_steps": 1}, STEP_LIMIT_NOTE),
			("time_limit", {"max_seconds": 5}, TIME_LIMIT_NOTE),
			("cost_limit", {"max_cost": "0.10"}, COST_LIMIT_NOTE),
		):
			with self.subTest(code=code), CcP365TrialSite() as site:
				site.conf[LIMITS_KEY] = limits
				site.paid.seconds = {STOCK: 10.0}
				site.paid.cost = {STOCK: "0.10"}
				missing = self._ask_with_failing_stock(site)
				self.assertEqual({entry["reason_code"] for entry in missing.values()}, {code})
				self.assertEqual(missing["stock"]["message"], UNFINISHED_NOTES[code].format("stock"))
				self.assertEqual(missing["price"]["message"], not_run_note.format("price"))
				self.assertEqual(missing["note"]["message"], not_run_note.format("note"))
				self.assertNotEqual(
					site.turkish_catalog.get((UNFINISHED_NOTES[code], "platform_core.ai"), UNFINISHED_NOTES[code]),
					UNFINISHED_NOTES[code],
				)

	def test_task_behind_a_real_failure_still_names_the_failed_step(self) -> None:
		with CcP365TrialSite() as site:
			# The declared costs let one read start at a time. The third step is the first supplier call.
			site.conf[LIMITS_KEY] = {"max_steps": 3, "max_cost": "0.50"}
			site.paid.extra = {STOCK: {"value": 5}, SUPPLIER: {"value": 5}}
			site.model.plan = {
				"language": "en",
				"mode": "delegate",
				"tasks": [
					_task("stock", STOCK),
					_task("supplier", SUPPLIER),
					_task("price", PRICE, "stock", "supplier"),
				],
			}
			reply = site.ask("Stock, supplier, then price of ITEM-365?")
			self.assertEqual(site.paid.calls, [STOCK, STOCK, SUPPLIER])
			missing = {entry["task"]: entry for entry in reply["missing"]}
			self.assertEqual(missing["stock"]["reason_code"], "invalid_specialist_output")
			self.assertEqual(missing["supplier"]["reason_code"], "step_limit")
			self.assertEqual(missing["price"]["reason_code"], "dependency_failed")
			self.assertIn("an earlier step failed", missing["price"]["message"])


class ConductorLimitSettingTests(unittest.TestCase):
	"""Site setting, defaults, the step limit and the Turkish note."""

	def test_step_limit_stops_before_the_next_call(self) -> None:
		with CcP365TrialSite() as site:
			site.conf[LIMITS_KEY] = {"max_steps": 1}
			site.model.plan = {
				"language": "en",
				"mode": "delegate",
				"tasks": [_task("stock", STOCK), _task("price", PRICE)],
			}
			reply = site.ask("Stock and price of ITEM-365?")
			self.assertEqual(site.paid.calls, [STOCK])
			self.assertEqual(reply["stopped"]["reason_code"], "step_limit")
			self.assertEqual(
				reply["budget"]["limits"]["max_seconds"], 60.0, "a missing field uses its default"
			)

	def test_request_within_limits_is_answered_and_reports_usage(self) -> None:
		with CcP365TrialSite() as site:
			site.paid.cost = {STOCK: "0.05"}
			site.model.plan = {"language": "en", "mode": "delegate", "tasks": [_task("stock", STOCK)]}
			reply = site.ask("Stock of ITEM-365?")
			self.assertEqual(reply["status"], "answered")
			self.assertIsNone(reply["stopped"])
			self.assertEqual(
				reply["budget"]["limits"], {"max_steps": 12, "max_seconds": 60.0, "max_cost": "1.00"}
			)
			self.assertEqual(reply["budget"]["used"]["cost"], "0.05")

	def test_blank_setting_uses_the_defaults(self) -> None:
		with CcP365TrialSite() as site:
			site.conf[LIMITS_KEY] = ""
			site.model.plan = {"language": "en", "mode": "direct", "answer": "Hello."}
			reply = site.ask("Hello?")
			self.assertEqual(reply["budget"]["limits"]["max_steps"], 12)

	def test_invalid_setting_fails_closed_without_model_or_specialist_call(self) -> None:
		with CcP365TrialSite() as site:
			site.conf[LIMITS_KEY] = {"max_steps": 0, "max_cost": "-1"}
			reply = site.ask("Stock of ITEM-365?")
			self.assertEqual(reply["status"], "unavailable")
			self.assertEqual(site.model.requests, [])
			self.assertEqual(site.paid.calls, [])

	def test_stop_note_is_written_in_the_users_language(self) -> None:
		with CcP365TrialSite() as site:
			site.sign_in(MEMBER_EMAIL, language="tr")
			site.conf[LIMITS_KEY] = {"max_cost": "0.10"}
			site.paid.cost = {STOCK: "0.20"}
			site.model.plan = {
				"language": "tr",
				"mode": "delegate",
				"tasks": [_task("stock", STOCK), _task("price", PRICE, "stock")],
			}
			reply = site.ask("ITEM-365 için stok ve fiyat nedir?")
			turkish = site.turkish_catalog[(COST_LIMIT_NOTE, "platform_core.ai")]
			self.assertNotEqual(turkish, COST_LIMIT_NOTE)
			self.assertIn(turkish.format("price"), reply["answer"])


if __name__ == "__main__":
	unittest.main()
