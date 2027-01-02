# SPDX-License-Identifier: MIT
"""Frappe adapters of the team notebook. Only this file and `ai_tools.py` talk to the site."""

from __future__ import annotations

import json

import frappe

from platform_core.sdk.webhooks import publish_event

from sdk_example.notebook import NOTE_DOCTYPE


class SiteNoteStore:
	"""Reads and writes `SDE Team Note`. Frappe checks the session user's record rights."""

	def insert(self, title: str, content: str) -> str:
		return frappe.get_doc({"doctype": NOTE_DOCTYPE, "title": title, "content": content}).insert().name

	def recent(self, limit: int) -> list[dict]:
		return frappe.get_list(NOTE_DOCTYPE, fields=["name", "title", "content", "modified"],
			order_by="modified desc", limit_page_length=limit)


class SiteNoteEvents:
	"""Queues the event after commit. One company site is one company, so the site names the company."""

	def publish(self, event: str, note: str) -> None:
		publish_event(event, frappe.local.site, json.dumps({"type": event, "data": {"note": note}}).encode())


class SiteAccess:
	def allowed(self, doctype: str, right: str) -> bool:
		return bool(frappe.has_permission(doctype, ptype=right))


class SiteRequest:
	"""The SDK `call_action` endpoint passes no arguments, so the action reads the request body."""

	def get(self, key: str) -> object:
		return frappe.form_dict.get(key)
