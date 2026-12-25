# SPDX-License-Identifier: AGPL-3.0
"""CC-45: remove a company's approved records whose retention period has ended.

A ``PTR Retention Record`` belongs to one company (a Press ``Team``). A record leaves the database
only when all of these are true:

- the company approved the deletion: the status is "Approved", with an approver and a time,
- the retention period has ended: ``retain_until`` is set and lies in the past,
- the record has no legal hold.

Pending records and records under legal hold stay. The cleanup never reads or removes the records
of another company. It never changes a retention period.

A System Manager starts the cleanup for one company through ``press_tr.api.retention.purge_expired_records``.
"""

from datetime import datetime

RETENTION_RECORD = "PTR Retention Record"
APPROVED = "Approved"
OPERATOR_ROLE = "System Manager"
PAGE_SIZE = 100
FIELDS = ("name", "team", "deletion_status", "approved_by", "approved_at", "retain_until", "legal_hold")


def is_removable(record, now: datetime) -> bool:
	"""True when the company approved the deletion, retention ended and no legal hold applies."""
	approved_at = record.get("approved_at")
	retain_until = record.get("retain_until")
	return (
		record.get("deletion_status") == APPROVED
		and bool(record.get("approved_by"))
		and isinstance(approved_at, datetime)
		and approved_at <= now
		and isinstance(retain_until, datetime)
		and retain_until <= now
		and not record.get("legal_hold")
	)


class FrappeRetentionStore:
	"""Reads and removes ``PTR Retention Record`` rows through Frappe."""

	def __init__(self, frappe_module):
		self.frappe = frappe_module

	def candidates(self, team: str, now: datetime):
		"""Yield the approved, expired and unheld records of one company, page by page."""
		filters = {
			"team": team,
			"deletion_status": APPROVED,
			"legal_hold": 0,
			"retain_until": ["<=", now],
		}
		last = None
		while True:
			page_filters = dict(filters)
			if last is not None:
				page_filters["name"] = [">", last]
			rows = self.frappe.get_all(
				RETENTION_RECORD,
				filters=page_filters,
				fields=list(FIELDS),
				order_by="name asc",
				limit=PAGE_SIZE,
			)
			yield from rows
			if len(rows) < PAGE_SIZE:
				return
			last = rows[-1]["name"]

	def current(self, name: str):
		"""Read the record again under a row lock, so a new hold or a new period is seen."""
		return self.frappe.db.get_value(RETENTION_RECORD, name, list(FIELDS), as_dict=True, for_update=True)

	def remove(self, name: str) -> None:
		# delete_doc checks the delete permission of the current user on this record.
		self.frappe.delete_doc(RETENTION_RECORD, name)


class RetentionCleanup:
	"""Remove only the removable records of one company."""

	def __init__(self, store, now: datetime):
		self.store = store
		self.now = now

	def run(self, team: str) -> list[str]:
		removed = []
		for row in list(self.store.candidates(team, self.now)):
			record = self.store.current(row["name"])
			# The database filter is a first pass. The decision uses the locked row only.
			if not record or record.get("team") != team or not is_removable(record, self.now):
				continue
			self.store.remove(record["name"])
			removed.append(record["name"])
		return removed
