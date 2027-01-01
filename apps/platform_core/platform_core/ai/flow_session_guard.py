# SPDX-License-Identifier: MIT
"""CC-P373: Flow opens no session that approves its own actions.

Flow (`frappe.flow.lib.session.new_session`, Frappe 16.68.0) inserts the "Flow Session" row before
it starts the session on the flow server. A record event that fires a Flow Trigger starts its session
with `source = "Trigger"`, and Flow forces `approval_mode = "Auto-approve"` on it. Such a session runs
every tool call without a user's approval. The `before_insert` hook refuses the row, so the insert
fails and the flow server never gets the session. Frappe and Flow stay unchanged (M-4).
"""

REFUSED_SOURCES = frozenset({"Trigger"})
REFUSED_APPROVAL_MODES = frozenset({"Auto-approve"})
REFUSAL = "A Flow session that approves its own actions is not allowed on this site."


class FlowSessionPolicy:
	"""Decides whether a new Flow Session may open. It needs no Frappe import."""

	def __init__(self, refused_sources=REFUSED_SOURCES, refused_approval_modes=REFUSED_APPROVAL_MODES):
		self._refused_sources = frozenset(refused_sources)
		self._refused_approval_modes = frozenset(refused_approval_modes)

	def allows(self, source, approval_mode) -> bool:
		"""A session started by an event, or one with automatic approval, never opens."""
		return source not in self._refused_sources and approval_mode not in self._refused_approval_modes


def refuse_unattended_session(doc, method=None) -> None:
	"""doc_events hook of "Flow Session" `before_insert`: refuse a Trigger or Auto-approve session."""
	import frappe
	from frappe import _

	if not FlowSessionPolicy().allows(doc.get("source"), doc.get("approval_mode")):
		frappe.throw(_(REFUSAL, context="platform_core.ai"), frappe.PermissionError)
