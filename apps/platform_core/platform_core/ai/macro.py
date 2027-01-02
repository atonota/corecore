"""Tool macros: repeated registered tool steps run as one command the user starts (CC-P392).

A macro is a fixed list of registered tools. Only an explicit call runs it. Nothing starts it
on its own. Every step goes through `registry.call_tool`, so a write step still only opens a
proposal that waits for a human approval. The first failed step stops the macro and the reply
names that step. Later steps do not run.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from frappe import _

from platform_core.ai.errors import CONTEXT, ToolDenied, log_tool_error

MAX_STEPS = 10
STEP_KEYS = frozenset({"tool", "arguments"})


@dataclass(frozen=True)
class MacroStep:
	tool: str
	arguments: dict[str, Any]


@dataclass(frozen=True)
class ToolMacro:
	name: str
	steps: tuple[MacroStep, ...]

	@classmethod
	def build(cls, name: Any, steps: Any, tool_finder: Callable[[str], Any]) -> "ToolMacro":
		"""Check every step before any step runs. Raises `ToolDenied` for an invalid macro."""
		if not isinstance(name, str) or not name.strip():
			raise ToolDenied("invalid_arguments", _("The macro needs a name.", context=CONTEXT))
		if not isinstance(steps, list | tuple) or not 1 <= len(steps) <= MAX_STEPS:
			raise ToolDenied(
				"invalid_arguments",
				_("A macro has between 1 and {0} steps.", context=CONTEXT).format(MAX_STEPS),
			)
		built = []
		for number, step in enumerate(steps, start=1):
			step = step if isinstance(step, Mapping) else {}
			tool_name = step.get("tool")
			tool = tool_finder(tool_name) if isinstance(tool_name, str) else None
			# Specialists have their own delegation path. `call_tool` refuses them as well.
			if tool is None or getattr(tool, "specialist", None) is not None:
				raise ToolDenied(
					"unknown_tool",
					_("Macro step {0} is not a registered tool.", context=CONTEXT).format(number),
				)
			arguments = step.get("arguments", {})
			if set(step) - STEP_KEYS or not isinstance(arguments, Mapping):
				raise ToolDenied(
					"invalid_arguments",
					_("Macro step {0} has invalid arguments.", context=CONTEXT).format(number),
				)
			built.append(MacroStep(tool_name, dict(arguments)))
		return cls(name.strip(), tuple(built))


class MacroRunner:
	"""Run the steps of a macro in order through the single tool entry point."""

	def __init__(
		self,
		*,
		tool_finder: Callable[[str], Any] | None = None,
		tool_caller: Callable[[str, dict], Any] | None = None,
	) -> None:
		if tool_finder is None or tool_caller is None:
			from platform_core.ai import registry

			tool_finder = tool_finder or registry.find
			tool_caller = tool_caller or registry.call_tool
		self._tool_finder = tool_finder
		self._tool_caller = tool_caller

	def run(self, name: Any, steps: Any) -> dict[str, Any]:
		macro = ToolMacro.build(name, steps, self._tool_finder)
		done: list[dict[str, Any]] = []
		for number, step in enumerate(macro.steps, start=1):
			try:
				output = self._tool_caller(step.tool, dict(step.arguments))
			except ToolDenied as denied:
				return self._stopped(macro, done, number, step.tool, denied.code)
			except Exception as error:
				# `call_tool` has logged the step already. The text may carry personal data.
				log_tool_error(step.tool, error)
				return self._stopped(macro, done, number, step.tool, "internal_error")
			waits = isinstance(output, Mapping) and output.get("status") == "approval_required"
			done.append(
				{
					"step": number,
					"tool": step.tool,
					"status": "approval_required" if waits else "done",
					"output": output,
				}
			)
		waiting = any(row["status"] == "approval_required" for row in done)
		return {
			"macro": macro.name,
			"status": "approval_required" if waiting else "done",
			"steps": done,
		}

	@staticmethod
	def _stopped(macro: ToolMacro, done: list, number: int, tool_name: str, code: str) -> dict[str, Any]:
		return {
			"macro": macro.name,
			"status": "stopped",
			"stopped_at": {"step": number, "tool": tool_name, "code": code},
			"message": _(
				"The macro stopped at step {0} ({1}). The later steps did not run.", context=CONTEXT
			).format(number, tool_name),
			"steps": done,
		}


def run_macro(name: str, steps: list[dict]) -> dict[str, Any]:
	"""Run a macro the signed-in user started. Each write step opens a proposal to approve."""
	return MacroRunner().run(name, steps)
