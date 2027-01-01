# SPDX-License-Identifier: MIT
"""CC-P401: a self-starting agent runs with its owner's current rights and only opens proposals.

The trial site "cc-p401" is represented by a fake clock, a fake tick event and a fake model.
No bench is needed:

	(cd apps/platform_core && python3 -B -m unittest platform_core.ai.tests.test_cc_p401 -v)
"""

import threading
import unittest

from platform_core.ai import scheduled_agent
from platform_core.ai.scheduled_agent import ScheduledAgent, ScheduledAgentLauncher
from platform_core.sdk.scheduled import ScheduledJobRunner
from platform_core.tests.test_cc_186 import Clock, MemoryLockStore

OWNER = "owner@example.test"
RECORD = {"doctype": "ToDo", "name": "TODO-0001", "description": "Ornek gorev"}


def fake_model(agent):
	"""The model wants to change the sample record."""
	return {"tool": "plt_update_document", "arguments": {**agent.arguments, "values": {"status": "Closed"}}}


class FakeSite:
	def __init__(self):
		self.rights = {OWNER}
		self.proposals = []
		self.record = dict(RECORD)

	def owner_denial(self, owner, tool, arguments):
		return None if owner in self.rights else "owner_lost_permission"

	def propose(self, owner, tool, arguments):
		self.proposals.append((owner, tool, arguments))
		return f"PROP-{len(self.proposals)}"


def launcher(site, clock, store=None, approved=True):
	agents = {"daily-close": ScheduledAgent("daily-close", OWNER, {"doctype": "ToDo", "name": "TODO-0001"}, 86400)}
	return ScheduledAgentLauncher(
		agents,
		ScheduledJobRunner(store or MemoryLockStore(clock), clock),
		fake_model,
		site.owner_denial,
		site.propose,
		exception_approved=lambda: approved,
	)


class TestCCP401ScheduledAgent(unittest.TestCase):
	def setUp(self):
		# Thursday 31 December 2026, 06:00 UTC. Sample time, no real data.
		self.clock = Clock(1798696800)
		self.site = FakeSite()

	def test_cc_p401_a_due_agent_only_opens_a_proposal(self):
		agent_launcher = launcher(self.site, self.clock)
		outcome = agent_launcher.tick("daily-close")
		self.assertEqual(outcome, {"status": "proposed", "proposal_id": "PROP-1"})
		self.assertEqual(self.site.proposals[0][0], OWNER)
		self.assertEqual(self.site.record, RECORD)
		self.assertEqual(agent_launcher.view(OWNER, "daily-close")["runs"][-1]["status"], "proposed")

	def test_cc_p401_b_owner_without_permission_stops_the_run_and_logs_why(self):
		agent_launcher = launcher(self.site, self.clock)
		self.site.rights.clear()
		outcome = agent_launcher.tick("daily-close")
		self.assertEqual(outcome, {"status": "denied", "reason": "owner_lost_permission"})
		self.assertEqual(self.site.proposals, [])
		self.assertEqual(agent_launcher.view(OWNER, "daily-close")["runs"][-1]["reason"], "owner_lost_permission")

	def test_cc_p401_c_same_tick_on_two_workers_runs_once(self):
		store = MemoryLockStore(self.clock)
		workers = [launcher(self.site, self.clock, store) for _worker in range(2)]
		outcomes = []
		threads = [threading.Thread(target=lambda w=w: outcomes.append(w.tick("daily-close"))) for w in workers]
		for thread in threads:
			thread.start()
		for thread in threads:
			thread.join()
		self.assertEqual(len(self.site.proposals), 1)
		self.assertEqual(sorted(o["status"] for o in outcomes), ["proposed", "skipped"])

	def test_missing_exception_decision_keeps_the_agent_idle(self):
		outcome = launcher(self.site, self.clock, approved=False).tick("daily-close")
		self.assertEqual(outcome, {"status": "denied", "reason": "schedule_exception_pending"})
		self.assertFalse(scheduled_agent.SCHEDULE_EXCEPTION["approved"])
		self.assertEqual(self.site.proposals, [])

	def test_owner_sees_stops_and_closes_the_agent(self):
		agent_launcher = launcher(self.site, self.clock)
		with self.assertRaises(PermissionError):
			agent_launcher.stop("other@example.test", "daily-close")
		agent_launcher.stop(OWNER, "daily-close")
		self.assertEqual(agent_launcher.tick("daily-close"), {"status": "skipped", "reason": "stopped"})
		agent_launcher.close(OWNER, "daily-close")
		self.assertEqual(agent_launcher.view(OWNER, "daily-close")["status"], "closed")
		with self.assertRaises(ValueError):
			agent_launcher.stop(OWNER, "daily-close")
		self.assertEqual(self.site.proposals, [])
