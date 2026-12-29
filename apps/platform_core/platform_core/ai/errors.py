"""The denial type of the layer."""

# Translation context of every user-visible message of this layer (O-23). A context keeps the
# layer's Turkish text from overriding Frappe's own translation of the same English words.
CONTEXT = "platform_core.ai"


class ToolDenied(Exception):
	"""Denial of a tool call for a known reason.

	The `code` value comes from the `DenyReason` list in the contract and is written to the log.
	"""

	def __init__(self, code: str, message: str, *, tool_name: str | None = None):
		super().__init__(message)
		self.code = code
		# Set when another tool than the called one is to blame, for example a fallback specialist.
		self.tool_name = tool_name


# Server log of the layer. A file under the bench's `logs` folder, shared by all sites.
SERVER_LOG = "platform_core.ai"


def log_tool_error(tool_name: str, error: Exception) -> None:
	"""Write a refused tool call to the server log: the tool and the error type, never the text.

	The text of a tool's error may carry a field value, which can be personal data. So it is
	neither returned nor stored.
	"""
	import frappe

	frappe.logger(SERVER_LOG, allow_site=False).warning(
		"AI tool %s raised %s", tool_name, type(error).__name__
	)


def traceback_without_text(error: Exception) -> str:
	"""Where an unexpected error happened and its type, for the error log. The error's text is left out."""
	import traceback

	return "".join(traceback.format_tb(error.__traceback__)) + type(error).__name__


def suspicious_instruction(pattern_ids: list[str]) -> ToolDenied:
	from frappe import _

	message = _("The write was stopped because it matched these instruction patterns: {0}.", context=CONTEXT)
	return ToolDenied("suspicious_instruction", message.format(", ".join(pattern_ids)))
