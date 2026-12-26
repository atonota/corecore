# SPDX-License-Identifier: AGPL-3.0
"""CC-45: remove a company's approved records whose retention period has ended.

A ``PTR Retention Record`` belongs to one company (a Press ``Team``). A record leaves the database
only when all of these are true:

- the company approved the deletion: the status is "Approved", with an approver and a time,
- the retention period has ended: ``retain_until`` is set and lies in the past,
- the record has no legal hold.

Pending records and records under legal hold stay. The cleanup never reads or removes the records
of another company. It never changes a retention period.

CC-P223: the cleanup deletes permanently. Frappe keeps no copy in "Deleted Document". When at least
one record of the company is removed, the company's personal records are removed too. Their
document types are in ``TEAM_PERSONAL_DOCTYPES``. A legal hold on any record of the company stops
the whole cleanup of that company: nothing is removed.

A System Manager starts the cleanup for one company through ``press_tr.api.retention.purge_expired_records``.
"""

from datetime import datetime

RETENTION_RECORD = "PTR Retention Record"
APPROVED = "Approved"
OPERATOR_ROLE = "System Manager"
PAGE_SIZE = 100
# CC-P223: every document type that holds the personal data of one company. Each type has a
# ``team`` link. Add a new type here so the retention cleanup removes it too.
TEAM_PERSONAL_DOCTYPES = ("PTR Team Invitation",)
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

	def has_legal_hold(self, team: str) -> bool:
		"""True when any record of the company is under legal hold. The read locks the row."""
		held = self.frappe.db.get_value(
			RETENTION_RECORD, {"team": team, "legal_hold": 1}, "name", for_update=True
		)
		return bool(held)

	def remove(self, name: str) -> None:
		# delete_doc checks the delete permission of the current user on this record.
		# delete_permanently keeps no copy in "Deleted Document" (CC-P223).
		self.frappe.delete_doc(RETENTION_RECORD, name, delete_permanently=True)

	def remove_personal_records(self, team: str) -> int:
		"""Remove every personal record of one company permanently. Return the count."""
		count = 0
		for doctype in TEAM_PERSONAL_DOCTYPES:
			while True:
				names = self.frappe.get_all(
					doctype, filters={"team": team}, pluck="name", order_by="name asc", limit=PAGE_SIZE
				)
				for name in names:
					# ignore-permissions: purge_expired_records checked the System Manager role and the company write permission. These types grant no delete permission to any role.
					self.frappe.delete_doc(doctype, name, ignore_permissions=True, delete_permanently=True)
				count += len(names)
				if len(names) < PAGE_SIZE:
					break
		return count


class RetentionCleanup:
	"""Remove only the removable records of one company."""

	def __init__(self, store, now: datetime):
		self.store = store
		self.now = now

	def run(self, team: str) -> list[str]:
		# A legal hold on any record of the company keeps every record of the company (CC-P223).
		if self.store.has_legal_hold(team):
			return []
		removable = []
		for row in list(self.store.candidates(team, self.now)):
			record = self.store.current(row["name"])
			# The database filter is a first pass. The decision uses the locked row only.
			if not record or record.get("team") != team or not is_removable(record, self.now):
				continue
			removable.append(record["name"])
		if not removable:
			return []
		# The personal records go first. If this fails, the retention records stay for the next run.
		self.store.remove_personal_records(team)
		for name in removable:
			self.store.remove(name)
		return removable
