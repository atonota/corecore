# SPDX-License-Identifier: MIT
"""Record rule of the read-only Frappe Assistant Core gate (CC-P400).

`access.hooks` asks `record_closed` for every record and list, and `assistant_core_adapter.guard_document`
asks it before every write. The rule needs only Frappe, so the record hooks load no AI module.
"""

from __future__ import annotations

from typing import Any

import frappe

# The app name of Frappe Assistant Core. `ai.assistant_core_gate.FAC_APP` holds the same name.
FAC_APP = "frappe_assistant_core"
# Set while FAC runs the gate's read tool, so that FAC's own bookkeeping on its records still works.
GATE_RUN_FLAG = "assistant_core_gate_run"
DOCTYPES_FLAG = "assistant_core_doctypes"


def assistant_core_doctypes() -> frozenset[str]:
	"""Every DocType of FAC's modules. Empty without FAC. Frappe resets its flags for every request."""
	if frappe.flags.get(DOCTYPES_FLAG) is None:
		installed = FAC_APP in (frappe.get_installed_apps() or [])
		modules = list(frappe.get_module_list(FAC_APP)) if installed else []
		# list-limit: the DocTypes of one installed app, a fixed catalogue.
		found = (
			frappe.get_all("DocType", filters={"module": ["in", modules]}, pluck="name") if modules else []
		)
		frappe.flags[DOCTYPES_FLAG] = frozenset(found)
	return frappe.flags[DOCTYPES_FLAG]


def _system_work(user: str) -> bool:
	"""Install, migration, patches, the gate's read call and Administrator outside a web request."""
	flags = frappe.flags
	if (
		flags.get("in_install")
		or flags.get("in_migrate")
		or flags.get("in_patch")
		or flags.get(GATE_RUN_FLAG)
	):
		return True
	return user == "Administrator" and getattr(frappe.local, "request", None) is None


def record_closed(doctype: Any, user: str | None = None) -> bool:
	"""Record hooks: a record of a FAC DocType is closed to every read, write, creation and deletion."""
	if not isinstance(doctype, str) or _system_work(user or frappe.session.user):
		return False
	return doctype in assistant_core_doctypes()
