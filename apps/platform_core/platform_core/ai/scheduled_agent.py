# SPDX-License-Identifier: MIT
"""Corecore's own launcher for a self-starting agent (CC-P401).

The scheduler rule forbids timed jobs today. The owner's decision 1 on an exception for agents is
still pending, so `SCHEDULE_EXCEPTION` stays unapproved and every tick is refused with a logged
reason. The exception, once approved, covers this file only. Nothing here registers a timed job:
a tick is an event that the caller sends, and Flow's trigger is not used because it does not wait
for approval.

Each tick:

1. runs once per period across all workers (`sdk.scheduled.ScheduledJobRunner`),
2. checks the owner's rights at that moment and stops with a logged reason when they are gone,
3. asks the model for a change and only opens a proposal as the owner. It never writes a record.

The owner sees the agent and its runs, and may stop or close it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from platform_core.sdk.scheduled import ScheduledJobRunner

SCHEDULE_EXCEPTION = {"file": "apps/platform_core/platform_core/ai/scheduled_agent.py", "approved": False}
ACTIVE, STOPPED, CLOSED = "active", "stopped", "closed"
MAX_RUNS = 50


@dataclass
class ScheduledAgent:
	name: str
	owner: str
	arguments: dict
	period_seconds: int
	status: str = ACTIVE
	runs: list[dict] = field(default_factory=list)


class ScheduledAgentLauncher:
	"""Starts due agents with their owner's current rights. Its only output is a proposal."""

	def __init__(
		self,
		agents: dict[str, ScheduledAgent],
		runner: ScheduledJobRunner,
		model: Callable[[ScheduledAgent], dict | None],
		owner_denial: Callable[[str, str, dict], str | None],
		propose: Callable[[str, str, dict], str],
		exception_approved: Callable[[], bool] = lambda: bool(SCHEDULE_EXCEPTION["approved"]),
	):
		self.agents = agents
		self.runner = runner
		self.model = model
		# Returns a fixed reason when the owner may not run the tool on these arguments now.
		self.owner_denial = owner_denial
		# Opens a proposal as the owner and returns its ID. It never applies the change.
		self.propose = propose
		self.exception_approved = exception_approved

	def tick(self, name: str) -> dict:
		"""Handle one due event for the agent `name` and log the outcome on the agent."""
		agent = self.agents[name]
		if not self.exception_approved():
			return _log(agent, {"status": "denied", "reason": "schedule_exception_pending"})
		if agent.status != ACTIVE:
			return {"status": "skipped", "reason": agent.status}
		outcome = self.runner.run(
			f"scheduled_agent:{name}",
			lambda: self._run(agent),
			period_seconds=agent.period_seconds,
			lease_seconds=agent.period_seconds,
		)
		return outcome.result_value if outcome.ran else {"status": "skipped", "reason": "already_running"}

	def _run(self, agent: ScheduledAgent) -> dict:
		# The owner's rights are read again on every run, before the model sees anything.
		reason = self.owner_denial(agent.owner, "", agent.arguments)
		if reason:
			return _log(agent, {"status": "denied", "reason": reason})
		plan = self.model(agent)
		if not plan:
			return _log(agent, {"status": "idle"})
		tool, arguments = plan["tool"], plan.get("arguments") or {}
		reason = self.owner_denial(agent.owner, tool, arguments)
		if reason:
			return _log(agent, {"status": "denied", "reason": reason})
		return _log(agent, {"status": "proposed", "proposal_id": self.propose(agent.owner, tool, arguments)})

	def view(self, actor: str, name: str) -> dict:
		agent = self._owned(actor, name)
		return {"name": agent.name, "status": agent.status, "runs": [dict(run) for run in agent.runs]}

	def stop(self, actor: str, name: str) -> None:
		self._set_status(actor, name, STOPPED)

	def close(self, actor: str, name: str) -> None:
		self._set_status(actor, name, CLOSED)

	def _set_status(self, actor: str, name: str, status: str) -> None:
		agent = self._owned(actor, name)
		if agent.status == CLOSED:
			raise ValueError("A closed agent cannot change")
		agent.status = status

	def _owned(self, actor: str, name: str) -> ScheduledAgent:
		agent = self.agents.get(name)
		# A missing agent and another owner's agent get the same answer.
		if agent is None or agent.owner != actor:
			raise PermissionError("agent_not_found")
		return agent


def _log(agent: ScheduledAgent, entry: dict) -> dict:
	agent.runs.append(dict(entry))
	del agent.runs[:-MAX_RUNS]
	return entry


def site_owner_denial(owner: str, tool_name: str, arguments: dict) -> str | None:
	"""The owner's rights on the site now: an enabled user, the tool's roles and write permission."""
	import frappe

	from platform_core.ai import registry, store

	if owner in ("", "Guest") or not store.user_enabled(owner):
		return "owner_disabled"
	if tool_name:
		tool = registry.find(tool_name)
		if tool is None or tool.kind != "write":
			return "tool_not_allowed"
		if tool.roles and not set(tool.roles) & set(frappe.get_roles(owner)):
			return "owner_role_missing"
	doctype, name = arguments.get("doctype"), arguments.get("name")
	if doctype and not frappe.has_permission(doctype, "write", name, user=owner):
		return "owner_lost_permission"
	return None


def site_propose(owner: str, tool_name: str, arguments: dict) -> str:
	"""Open a proposal as the owner through the shared approval path and return its ID."""
	import frappe

	from platform_core.ai import proposals, registry

	earlier = frappe.session.user
	frappe.set_user(owner)
	try:
		tool = registry.find(tool_name)
		checked = tool.arguments.model_validate(arguments).model_dump()
		return proposals.open_proposal(tool, checked)[0]["proposal_id"]
	finally:
		frappe.set_user(earlier)
