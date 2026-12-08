"""The `PTR MCP Call` history: one row for every call to the press_tr MCP server."""

import functools
import inspect
import json
import re

import frappe

DOCTYPE = "PTR MCP Call"
MAX_TEXT = 2000
REDACTED = "[REDACTED]"
SECRET_KEY = re.compile(
	r"(^|_)(password|passwd|pwd|passphrase|secret|secrets|secretkey|clientsecret|token|accesstoken|key|keys"
	r"|apikey|credential|credentials|authorization|otp|signature|salt|cookie|sid|pem)(_|$)",
	re.IGNORECASE,
)


def _redact(payload):
	if isinstance(payload, dict):
		return {
			str(key): (REDACTED if SECRET_KEY.search(str(key)) else _redact(child))
			for key, child in payload.items()
		}
	if isinstance(payload, (list, tuple)):
		return [_redact(child) for child in payload]
	return payload


def _text(payload) -> str:
	return json.dumps(_redact(payload), default=str, sort_keys=True)[:MAX_TEXT]


def _write(tool: str, status: str, arguments: dict, error: str = "", commit: bool = False) -> None:
	doc = frappe.get_doc(
		{
			"doctype": DOCTYPE,
			"tool": tool,
			"status": status,
			"user": frappe.session.user,
			"request_ip": getattr(frappe.local, "request_ip", None) or "",
			"arguments": _text(arguments),
			"error": error[:MAX_TEXT],
		}
	)
	previous_flag = doc.flags.ignore_permissions
	try:
		# ignore-permissions: the history DocType gives no role create rights; only server code adds a row.
		doc.insert(ignore_permissions=True)
	finally:
		doc.flags.ignore_permissions = previous_flag
	if commit:
		# The error response rolls the request back. The history row must stay.
		frappe.db.commit()


def record_refusal(reason: str) -> None:
	_write("handler", "Refused", {}, reason, commit=True)


def recorded(fn):
	"""Write each call of a tool to the history.

	A result with `preview: True` is written as Preview. A raised error rolls back partial writes,
	is written as Failed, and is committed before the error leaves.
	"""

	signature = inspect.signature(fn)

	@functools.wraps(fn)
	def wrapper(*args, **kwargs):
		try:
			arguments = dict(signature.bind(*args, **kwargs).arguments)
		except TypeError:
			arguments = {"args": list(args), **kwargs}
		try:
			tool_result = fn(*args, **kwargs)
		except Exception as error:
			frappe.db.rollback()
			_write(fn.__name__, "Failed", arguments, f"{type(error).__name__}: {error}", commit=True)
			raise
		status = "Preview" if isinstance(tool_result, dict) and tool_result.get("preview") else "Done"
		_write(fn.__name__, status, arguments)
		return tool_result

	return wrapper
