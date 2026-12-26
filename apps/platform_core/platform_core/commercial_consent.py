# SPDX-License-Identifier: MIT
"""Site-local consent registry boundary. Registry writes must be idempotent."""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import frappe

DOCTYPE = "PLT Commercial Consent"


@dataclass(frozen=True)
class Decision:
	status: str
	confirmed_at: datetime | None = None


class IYSProvider(Protocol):
	def report(self, recipient: str, channel: str, status: str, confirmed_at) -> None:
		"""Return only after acknowledgement. Raise on failure."""
		...

	def decision(self, recipient: str, channel: str) -> Decision | None: ...


class FakeIYSProvider:
	"""Use Frappe's site-prefixed cache across separate bench and HTTP processes."""

	def __init__(self, cache):
		self.cache = cache

	def report(self, recipient, channel, status, confirmed_at):
		self.cache.hset(f"fake_iys:{channel}", recipient.lower(), Decision(status, confirmed_at))

	def decision(self, recipient, channel):
		return self.cache.hget(f"fake_iys:{channel}", recipient.lower())


def provider() -> IYSProvider:
	path = frappe.conf.get("iys_provider")
	if path == "fake":
		return FakeIYSProvider(frappe.cache)
	if not path:
		frappe.throw(frappe._("Configure the IYS provider for this site."))
	return frappe.get_attr(path)()


class CommercialConsent:
	def __init__(self, db, provider_factory):
		self.db = db
		self.provider_factory = provider_factory

	def allows_email(self, recipient: str) -> bool:
		local = self.db.get_value(
			DOCTYPE, {"recipient": recipient, "channel": "Email"}, ["status", "confirmed_at"]
		)
		if not local or local[0] != "Approved" or not local[1]:
			return False
		try:
			decision = self.provider_factory().decision(recipient, "Email")
			return decision is not None and decision.status == "Approved"
		except Exception:
			# Never include the address or provider response in logs.
			frappe.logger().warning("IYS_PROVIDER_UNAVAILABLE")
			return False

	@staticmethod
	def _record_names():
		# Use the immutable name as a cursor. Saving a decision changes its modified time.
		last = ""
		while names := frappe.get_list(
			DOCTYPE, filters={"name": [">", last]}, pluck="name", order_by="name asc", limit=100
		):
			yield from names
			last = names[-1]

	def sync(self) -> int:
		registry = self.provider_factory()
		changed = 0
		for name in self._record_names():
			doc = frappe.get_doc(DOCTYPE, name)
			doc.check_permission("write")
			decision = registry.decision(doc.recipient, doc.channel)
			if not decision or decision.status == doc.status:
				continue
			if decision.status not in ("Approved", "Rejected"):
				continue
			# Remote approval alone cannot replace local double opt-in evidence.
			if decision.status == "Approved":
				if not decision.confirmed_at:
					continue
				doc.confirmed_at = decision.confirmed_at
			doc.status = decision.status
			doc.source = "IYS"
			doc.flags.from_iys = True
			doc.save()
			changed += 1
		return changed


@frappe.whitelist(methods=["POST"])
def sync_commercial_consents() -> int:
	frappe.only_for("System Manager")
	if not frappe.has_permission(DOCTYPE, "write"):
		frappe.throw(frappe._("You cannot update commercial consents."), frappe.PermissionError)
	return CommercialConsent(frappe.db, provider).sync()
