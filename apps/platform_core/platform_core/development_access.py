"""Keep development endpoints off on tenant sites without the matching opt-in."""

import frappe
from frappe import _

_CONSOLE_MODULE = "frappe.desk.doctype.system_console.system_console"
_CONSOLE_PATHS = {"/app/system-console", "/desk/system-console"}
_CONSOLE_FOLDER = _CONSOLE_MODULE.rsplit(".", 1)[-1]
_SECOND_API_METHODS = "/api/v2/method/"


def _is_test_method(command: str) -> bool:
	modules = command.split(".")[:-1]
	return any(part == "tests" or part.startswith("test_") for part in modules) or (
		command.startswith("mobile_test_app.")
	)


def _controller_folder(path: str) -> str:
	"""Name the controller folder that "/api/v2/method/<DocType>/<method>" runs a method of.

	The framework builds the module name of a DocType with `frappe.scrub`. A path with one part behind
	the route names a function and no DocType. A path outside the route gives the empty text: such a
	path is empty or starts with "/".
	"""
	doctype, slash, _method = path.removeprefix(_SECOND_API_METHODS).partition("/")
	return frappe.scrub(doctype) if slash else ""


def _texts(held) -> list:
	"""List every text among the values of a request. A JSON body can nest them."""
	texts, pending = [], [held]
	while pending:
		part = pending.pop()
		if isinstance(part, str):
			texts.append(part)
		elif isinstance(part, dict):
			pending.extend(part.values())
		elif isinstance(part, list):
			pending.extend(part)
	return texts


def guard_builder_page(path: str) -> None:
	"""Block direct routes and aliases resolved by Frappe, including HTML pages."""
	root = path.strip("/ ").partition("/")[0].removesuffix(".html")
	if root in {"flow", "studio"}:
		frappe.throw(_("This development tool is disabled on this site."), frappe.PermissionError)


def guard_development_endpoints() -> None:
	path = frappe.local.request.path.rstrip("/")
	guard_builder_page(path)
	commands = [frappe.form_dict.get("cmd")]
	for prefix in ("/api/method/", "/api/v1/method/", _SECOND_API_METHODS):
		if path.startswith(prefix):
			commands.append(path.removeprefix(prefix))
			break
	methods = [command for command in commands if isinstance(command, str)]

	# Some framework functions run the function that one of their values names, so every value counts.
	console = (
		path in _CONSOLE_PATHS
		or _controller_folder(path) == _CONSOLE_FOLDER
		or any(text.startswith(_CONSOLE_MODULE + ".") for text in [*methods, *_texts(frappe.form_dict)])
	)
	if any(method.startswith(("frappe.flow.", "frappe.studio.")) for method in methods):
		frappe.throw(_("This development tool is disabled on this site."), frappe.PermissionError)
	test_endpoint = any(_is_test_method(method) for method in methods)
	if (console and frappe.conf.get("developer_mode") not in (1, "1")) or (
		test_endpoint and frappe.conf.get("allow_tests") not in (1, "1")
	):
		frappe.throw(_("This development tool is disabled on this site."), frappe.PermissionError)
