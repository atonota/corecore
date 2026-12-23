# SPDX-License-Identifier: MIT
"""G-140: discovery engine rules. No Frappe site is needed.

The expected results come from requirement G-140 in `src/data/requirements.json`:
applications declare rules; the server evaluates them with the user's rights and
suggests the next meaningful task; a suggestion can be dismissed and does not come back;
suggestions are frequency limited and their activation is measured.
Acceptance: no suggestion for a task the user may not do; a dismissed suggestion never returns.
"""

import unittest
from datetime import date

from platform_core.shell.discovery_rules import (
	MAX_IMPRESSION_DAYS,
	MAX_SUGGESTIONS,
	DiscoveryRuleError,
	activation_summary,
	normalize_rule,
	record_completed,
	record_dismissed,
	record_shown,
	select_suggestions,
	state_name,
)

TODAY = date(2026, 12, 22)
TOMORROW = date(2026, 12, 23)


def rule(**changes):
	raw = {
		"id": "define-leave-types",
		"app": "hrms_tr",
		"title": "Define leave types",
		"description": "Leave requests need at least one leave type.",
		"route": "/panel/leave-type/new",
		"doctype": "Leave Type",
		"ptype": "create",
		"condition": {"type": "no_records", "doctype": "Leave Type"},
		"priority": 10,
	}
	raw.update(changes)
	return raw


def fresh_state(rule_id="define-leave-types"):
	return {
		"rule_id": rule_id,
		"impressions": 0,
		"last_shown_on": None,
		"dismissed": False,
		"completed": False,
	}


class TestNormalizeRule(unittest.TestCase):
	def test_accepts_a_valid_rule(self):
		self.assertEqual(normalize_rule(rule())["id"], "define-leave-types")
		self.assertEqual(normalize_rule(rule())["condition"], {"type": "no_records", "doctype": "Leave Type"})

	def test_priority_is_optional(self):
		raw = rule()
		del raw["priority"]
		self.assertEqual(normalize_rule(raw)["priority"], 100)

	def test_refuses_a_broken_rule(self):
		cases = {
			"id": rule(id="Bad Id"),
			"app": rule(app=""),
			"title": rule(title=""),
			"route": rule(route="https://example.test/steal"),
			"ptype": rule(ptype="delete"),
			"doctype": rule(doctype=""),
			"condition": rule(condition={"type": "sql", "query": "select 1"}),
			"priority": rule(priority="high"),
			"fields": {**rule(), "extra": 1},
		}
		for code, raw in cases.items():
			with self.subTest(code=code):
				with self.assertRaises(DiscoveryRuleError) as caught:
					normalize_rule(raw)
				self.assertEqual(caught.exception.code, code)

	def test_route_must_stay_on_the_panel(self):
		for route in ("//example.test/panel", "/panel/../desk", "/desk/leave-type", "javascript:alert(1)"):
			with self.subTest(route=route):
				with self.assertRaises(DiscoveryRuleError):
					normalize_rule(rule(route=route))


class TestSelectSuggestions(unittest.TestCase):
	def select(self, rules, states=None, allowed=lambda r: True, needed=lambda r: True):
		return select_suggestions(
			[normalize_rule(r) for r in rules], states or {}, allowed=allowed, needed=needed
		)

	def test_suggests_a_needed_task_the_user_may_do(self):
		self.assertEqual([r["id"] for r in self.select([rule()])], ["define-leave-types"])

	def test_no_suggestion_for_a_task_the_user_may_not_do(self):
		self.assertEqual(self.select([rule()], allowed=lambda r: False), [])

	def test_permission_is_checked_before_the_condition(self):
		# The condition reads records. It must not run for a user without the right.
		calls = []
		self.select([rule()], allowed=lambda r: False, needed=lambda r: calls.append(r) or True)
		self.assertEqual(calls, [])

	def test_no_suggestion_when_the_task_is_done(self):
		self.assertEqual(self.select([rule()], needed=lambda r: False), [])

	def test_a_dismissed_suggestion_never_returns(self):
		state = record_dismissed(fresh_state())
		self.assertEqual(self.select([rule()], {"define-leave-types": state}), [])

	def test_a_completed_suggestion_never_returns(self):
		state = record_completed(fresh_state())
		self.assertEqual(self.select([rule()], {"define-leave-types": state}), [])

	def test_stops_after_the_impression_limit(self):
		state = fresh_state()
		day = TODAY
		for _day_number in range(MAX_IMPRESSION_DAYS):
			state = record_shown(state, day)
			day = date.fromordinal(day.toordinal() + 1)
		self.assertEqual(self.select([rule()], {"define-leave-types": state}), [])

	def test_returns_at_most_the_limit_in_priority_order(self):
		rules = [rule(id=f"task-{n}", priority=10 - n) for n in range(MAX_SUGGESTIONS + 2)]
		chosen = [r["id"] for r in self.select(rules)]
		self.assertEqual(len(chosen), MAX_SUGGESTIONS)
		self.assertEqual(chosen[0], f"task-{MAX_SUGGESTIONS + 1}")


class TestStateChanges(unittest.TestCase):
	def test_an_impression_counts_once_a_day(self):
		state = record_shown(fresh_state(), TODAY)
		state = record_shown(state, TODAY)
		self.assertEqual(state["impressions"], 1)
		state = record_shown(state, TOMORROW)
		self.assertEqual(state["impressions"], 2)
		self.assertEqual(state["last_shown_on"], TOMORROW)

	def test_changes_do_not_touch_the_input(self):
		state = fresh_state()
		record_dismissed(state)
		self.assertFalse(state["dismissed"])

	def test_state_name_hides_the_user(self):
		name = state_name("someone@example.test", "define-leave-types")
		self.assertTrue(name.startswith("DS-"))
		self.assertNotIn("someone", name)
		self.assertNotEqual(name, state_name("other@example.test", "define-leave-types"))


class TestActivationSummary(unittest.TestCase):
	def test_counts_users_per_rule(self):
		states = [
			{**fresh_state(), "impressions": 2},
			{**fresh_state(), "impressions": 1, "dismissed": True},
			{**fresh_state(), "impressions": 1, "completed": True},
			{**fresh_state("other"), "impressions": 0},
		]
		self.assertEqual(
			activation_summary(states),
			[
				{
					"rule_id": "define-leave-types",
					"shown": 3,
					"dismissed": 1,
					"completed": 1,
					"activation_rate": 0.3333,
				},
				{"rule_id": "other", "shown": 0, "dismissed": 0, "completed": 0, "activation_rate": 0.0},
			],
		)


if __name__ == "__main__":
	unittest.main()
