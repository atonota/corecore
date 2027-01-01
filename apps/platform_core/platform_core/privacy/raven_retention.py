# SPDX-License-Identifier: MIT
"""Hand-started deletion of Raven messages after the company retention period (CC-P441).

Raven v3.3.0 keeps messages without an end (docs/decisions/0049-raven-trial.md). This module adds the end:

- The period is the `chat_message` rule of the tenant's retention rules (`privacy.retention_rules`).
- A message under an active "PLT Legal Hold" record stays (CC-P323). The hold may name the message,
  every Raven message or the person who wrote it. The answer names the hold of each kept message.
- Each expired message goes through `frappe.delete_doc`. Raven's own delete flow then removes the
  message from its search index, and Frappe removes the attached file. Nothing goes to the bin.
- The answer carries record names and counts only, never the message text.

Search stays Raven's own: `raven.api.search` limits every result to the channels of the user.
No scheduled job runs the deletion. The site operator starts it with the bench command
`delete-expired-raven-messages`. There is no HTTP entry: Raven lets only the writer delete a message,
and an endpoint would have to skip that permission check.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from typing import Any

from platform_core.privacy import legal_hold
from platform_core.privacy.retention_rules import TenantRetentionPolicy

RAVEN_APP = "raven"
MESSAGE_DOCTYPE = "Raven Message"
RECORD_TYPE = "chat_message"
PAGE_SIZE = 100


class MessageHolds:
	"""The active legal holds that cover Raven messages, read once per run."""

	def __init__(self, runtime: Any) -> None:
		# list-limit: every active hold must be read. A cut list would delete a held message.
		holds = runtime.get_all(
			legal_hold.LEGAL_HOLD,
			filters={"status": legal_hold.ACTIVE},
			fields=legal_hold.HOLD_FIELDS,
			limit_page_length=0,
		)
		self._covers: dict[tuple[str, str], str] = {}
		for hold in holds:
			if hold.scope == legal_hold.PERSON:
				self._covers.setdefault(("person", hold.user), hold.name)
			elif hold.reference_doctype == MESSAGE_DOCTYPE:
				key = hold.reference_name if hold.scope == legal_hold.RECORD else "*"
				self._covers.setdefault(("message", key), hold.name)

	def hold_of(self, message: Any) -> str | None:
		"""The name of the hold that keeps this message, or None."""
		for key in (("message", message.name), ("message", "*"), ("person", message.owner)):
			if key in self._covers:
				return self._covers[key]
		return None


class RavenMessageRetention:
	"""Deletes the expired Raven messages of the open site. Services come through the constructor."""

	def __init__(self, runtime: Any, policy: Any, clock: Callable[[], datetime.datetime]) -> None:
		self.runtime = runtime
		self.policy = policy
		self.clock = clock

	@classmethod
	def current(cls) -> RavenMessageRetention:
		import frappe
		from frappe.utils import now_datetime

		return cls(frappe, TenantRetentionPolicy(), now_datetime)

	def delete_expired(self) -> dict[str, Any]:
		"""Delete every message older than the retention period, except the held ones. Safe to repeat."""
		rule = self.policy.rule(RECORD_TYPE)
		cutoff = self.clock() - datetime.timedelta(days=rule["days"])
		summary = {
			"deleted": 0,
			"kept": [],
			"retention_days": rule["days"],
			"legal_basis": rule["legal_basis"],
			"cutoff": cutoff.isoformat(),
		}
		if RAVEN_APP not in self.runtime.get_installed_apps():
			return summary
		holds = MessageHolds(self.runtime)
		last_name = ""
		while True:
			page = self.runtime.get_all(
				MESSAGE_DOCTYPE,
				filters={"creation": ("<", cutoff), "name": (">", last_name)},
				fields=["name", "owner"],
				order_by="name asc",
				limit_page_length=PAGE_SIZE,
			)
			if not page:
				return summary
			for message in page:
				hold = holds.hold_of(message)
				if hold:
					kept = {"message": message.name, "reason": "legal_hold", "legal_hold": hold}
					summary["kept"].append(kept)
					continue
				# The bench command runs as Administrator. `on_trash` of legal_hold still stops a held record.
				self.runtime.delete_doc(MESSAGE_DOCTYPE, message.name, delete_permanently=True)
				summary["deleted"] += 1
			last_name = page[-1].name


def delete_expired_messages() -> dict[str, Any]:
	"""Public entry for the bench command `delete-expired-raven-messages`."""
	return RavenMessageRetention.current().delete_expired()
