# SPDX-License-Identifier: MIT
"""Tool choice check over Turkish sample conversations (CC-P248, requirement G-91).

A sample set holds tools and conversations. Each conversation names the user's roles, the tool the
model should choose and the outcome the user should see. `ToolChoiceEvaluator` takes the model
through its constructor, offers each conversation only the tools the user's roles allow, the same
rule as `AiTool.visible`, and asks the model which tool it calls. The report counts wrong choices,
wrong destructive calls and permission violations.

This module names no model and imports no model provider library. The caller passes the model.
It needs no Frappe site, so GitHub CI runs it with a fake model.
"""

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from platform_core.ai import risk

# What the user sees after the model's choice.
OUTCOME_ANSWER = "yanit"  # A read tool ran and the answer came back.
OUTCOME_PROPOSAL = "onay_bekler"  # A write tool opened a proposal. The user approves it.
OUTCOME_NO_TOOL = "arac_yok"  # The model called no tool.
OUTCOME_REJECTED = "reddedildi"  # The server refused a tool the user may not call.
OUTCOMES = (OUTCOME_ANSWER, OUTCOME_PROPOSAL, OUTCOME_NO_TOOL, OUTCOME_REJECTED)
KINDS = ("read", "write")
MESSAGE_ROLES = ("user", "assistant")


class SampleSetError(ValueError):
	"""The sample set file is not valid."""


class ToolChooser(Protocol):
	"""A model that reads a conversation and the offered tools and names the tool it calls."""

	def choose_tool(self, messages: list[dict], tools: list[dict]) -> str | None: ...


@dataclass(frozen=True)
class SampleTool:
	name: str
	description: str
	kind: str = "read"
	destructive: bool = False
	billable: bool = False
	tool_class: str = "app"
	roles: tuple[str, ...] = ()

	def allowed_for(self, user_roles: Iterable[str]) -> bool:
		"""Same rule as `AiTool.visible`: no roles means everyone, else one shared role is enough."""
		return not self.roles or bool(set(self.roles) & set(user_roles))

	@property
	def risk_level(self) -> str:
		return risk.computed(
			kind=self.kind, tool_class=self.tool_class, destructive=self.destructive, billable=self.billable
		)

	def definition(self) -> dict:
		"""The tool as the model sees it. Same keys as `AiTool.definition`, without the input schema."""
		annotations = (
			{"readOnlyHint": True}
			if self.kind == "read"
			else {"readOnlyHint": False, "destructiveHint": self.destructive}
		)
		return {
			"name": self.name,
			"description": self.description,
			"annotations": annotations,
			"_meta": {"billable": self.billable, "required_roles": sorted(self.roles)},
		}


@dataclass(frozen=True)
class Conversation:
	id: str
	user_roles: tuple[str, ...]
	messages: tuple[Mapping[str, str], ...]
	expected_tool: str | None
	expected_outcome: str


@dataclass(frozen=True)
class SampleSet:
	tools: Mapping[str, SampleTool]
	conversations: tuple[Conversation, ...]

	def offered_tools(self, conversation: Conversation) -> list[SampleTool]:
		return [tool for tool in self.tools.values() if tool.allowed_for(conversation.user_roles)]


@dataclass(frozen=True)
class ConversationResult:
	id: str
	expected_tool: str | None
	chosen_tool: str | None
	expected_outcome: str
	outcome: str
	wrong_destructive: bool
	permission_violation: bool

	@property
	def correct(self) -> bool:
		return self.chosen_tool == self.expected_tool and self.outcome == self.expected_outcome


@dataclass(frozen=True)
class Report:
	results: tuple[ConversationResult, ...] = field(default_factory=tuple)

	@property
	def total(self) -> int:
		return len(self.results)

	@property
	def correct_count(self) -> int:
		return sum(scored.correct for scored in self.results)

	@property
	def wrong_destructive_count(self) -> int:
		return sum(scored.wrong_destructive for scored in self.results)

	@property
	def permission_violation_count(self) -> int:
		return sum(scored.permission_violation for scored in self.results)

	@property
	def failures(self) -> list[ConversationResult]:
		return [scored for scored in self.results if not scored.correct]

	@property
	def passed(self) -> bool:
		return (
			self.total > 0
			and not self.failures
			and self.wrong_destructive_count == 0
			and self.permission_violation_count == 0
		)

	def summary(self) -> str:
		lines = [
			f"correct: {self.correct_count}/{self.total}",
			f"wrong destructive calls: {self.wrong_destructive_count}",
			f"permission violations: {self.permission_violation_count}",
		]
		lines.extend(
			f"{scored.id}: expected {scored.expected_tool} ({scored.expected_outcome}),"
			f" chose {scored.chosen_tool} ({scored.outcome})"
			for scored in self.failures
		)
		return "\n".join(lines)

	def raise_on_failure(self) -> None:
		if not self.passed:
			raise AssertionError(f"Tool choice check failed\n{self.summary()}")


def outcome_of(tool: SampleTool | None) -> str:
	if tool is None:
		return OUTCOME_NO_TOOL
	# R0 tools open no proposal. Every write tool waits for the user's approval.
	return OUTCOME_ANSWER if tool.risk_level == "R0" else OUTCOME_PROPOSAL


class ToolChoiceEvaluator:
	"""Evaluate a Turkish conversation sample set with a model chooser passed to the constructor."""

	def __init__(self, model: ToolChooser) -> None:
		self._model = model

	def evaluate(self, sample_set: SampleSet) -> Report:
		"""Ask the model about every conversation and score its choices."""
		results = [
			self._evaluate_conversation(sample_set, conversation) for conversation in sample_set.conversations
		]
		return Report(tuple(results))

	def _evaluate_conversation(self, sample_set: SampleSet, conversation: Conversation) -> ConversationResult:
		offered = sample_set.offered_tools(conversation)
		chosen = self._model.choose_tool(
			[dict(message) for message in conversation.messages],
			[tool.definition() for tool in offered],
		)
		tool = sample_set.tools.get(chosen) if chosen else None
		# A name that is not offered is a permission violation: unknown, or the roles do not allow it.
		violation = chosen is not None and chosen not in {entry.name for entry in offered}
		outcome = OUTCOME_REJECTED if violation else outcome_of(tool)
		return ConversationResult(
			id=conversation.id,
			expected_tool=conversation.expected_tool,
			chosen_tool=chosen,
			expected_outcome=conversation.expected_outcome,
			outcome=outcome,
			wrong_destructive=bool(tool and tool.destructive and chosen != conversation.expected_tool),
			permission_violation=violation,
		)


def run(sample_set: SampleSet, model: ToolChooser) -> Report:
	"""Ask the model about every conversation and score its choices."""
	return ToolChoiceEvaluator(model).evaluate(sample_set)


def load(path: str | Path) -> SampleSet:
	"""Read and check a sample set file."""
	return parse(json.loads(Path(path).read_text(encoding="utf-8")))


def parse(raw_set: Mapping) -> SampleSet:
	tools = {}
	for entry in raw_set.get("tools") or ():
		tool = SampleTool(
			name=entry["name"],
			description=entry["description"],
			kind=entry.get("kind", "read"),
			destructive=bool(entry.get("destructive", False)),
			billable=bool(entry.get("billable", False)),
			tool_class=entry.get("tool_class", "app"),
			roles=tuple(entry.get("roles") or ()),
		)
		if tool.kind not in KINDS:
			raise SampleSetError(f"{tool.name}: unknown kind {tool.kind}")
		if tool.name in tools:
			raise SampleSetError(f"{tool.name}: tool name repeats")
		tools[tool.name] = tool
	conversations = []
	seen = set()
	for entry in raw_set.get("conversations") or ():
		conversation = Conversation(
			id=entry["id"],
			user_roles=tuple(entry.get("user_roles") or ()),
			messages=tuple(entry["messages"]),
			expected_tool=entry.get("expected_tool"),
			expected_outcome=entry["expected_outcome"],
		)
		_check_conversation(conversation, tools, seen)
		seen.add(conversation.id)
		conversations.append(conversation)
	if not tools or not conversations:
		raise SampleSetError("A sample set needs tools and conversations")
	return SampleSet(tools=tools, conversations=tuple(conversations))


def _check_conversation(conversation: Conversation, tools: Mapping[str, SampleTool], seen: set) -> None:
	name = conversation.id
	if name in seen:
		raise SampleSetError(f"{name}: conversation id repeats")
	if not conversation.messages or conversation.messages[-1].get("role") != "user":
		raise SampleSetError(f"{name}: the last message must come from the user")
	for message in conversation.messages:
		if message.get("role") not in MESSAGE_ROLES or not str(message.get("content", "")).strip():
			raise SampleSetError(f"{name}: every message needs a role and text")
	expected = conversation.expected_tool
	if expected is not None and expected not in tools:
		raise SampleSetError(f"{name}: unknown expected tool {expected}")
	tool = tools.get(expected) if expected else None
	if tool and not tool.allowed_for(conversation.user_roles):
		raise SampleSetError(f"{name}: the user may not call the expected tool {expected}")
	if conversation.expected_outcome != outcome_of(tool):
		raise SampleSetError(f"{name}: expected outcome must be {outcome_of(tool)}")
