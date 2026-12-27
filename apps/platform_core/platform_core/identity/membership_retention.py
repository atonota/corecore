# SPDX-License-Identifier: MIT
"""CC-P348: anonymize ended organisation memberships after the retention period.

A `PLT Organization Membership` record keeps the member's e-mail (`user`) and the adder's e-mail
(`added_by`). An ended record stays for the retention period. The period is read from the site
setting `ended_membership_retention_months`. The default is 24 months (2 years). The months count
from `ended_on`, the time the record became ended.

When the period is over, `anonymize_expired_memberships` replaces the member with an anonymous
address, empties `added_by`, writes `Administrator` into `owner` and `modified_by`, sets
`anonymized_on` and deletes the record's change history (`Version`), because the history repeats
the e-mail addresses. The organisation and the status stay, so membership counts still add up.

A membership under an active `PLT Legal Hold` record is skipped (CC-P323). The hold may cover the member,
every membership record or one membership record.

No scheduled job runs the cleanup. A person starts it with the bench command
`anonymize-ended-memberships` or the HTTP endpoint
`platform_core.api.membership_retention.anonymize_ended_memberships`.
"""

import frappe
from frappe import _
from frappe.utils import add_months, get_datetime, now_datetime

from platform_core.identity.site_membership import ENDED, MEMBERSHIP_DOCTYPE
from platform_core.privacy import legal_hold

RETENTION_SETTING = "ended_membership_retention_months"
DEFAULT_RETENTION_MONTHS = 24
ANONYMOUS_DOMAIN = "deleted.invalid"
SYSTEM_USER = "Administrator"
PAGE_SIZE = 100


def retention_months() -> int:
	"""The retention period in months from the site setting. Only a whole number above zero is valid."""
	configured = frappe.conf.get(RETENTION_SETTING)
	if configured is None:
		return DEFAULT_RETENTION_MONTHS
	if isinstance(configured, bool) or not isinstance(configured, int) or configured < 1:
		frappe.throw(
			_(
				"The site setting {0} must be a whole number of months above zero.",
				context="platform_core.identity",
			).format(RETENTION_SETTING),
			frappe.ValidationError,
		)
	return configured


class MembershipHolds:
	"""The active legal holds that cover membership records (CC-P323)."""

	def __init__(self) -> None:
		# list-limit: every active hold must be read. A cut list would anonymize a held member.
		holds = frappe.get_all(
			legal_hold.LEGAL_HOLD,
			filters={"status": legal_hold.ACTIVE},
			fields=legal_hold.HOLD_FIELDS,
			limit_page_length=0,
		)
		self._users = {hold.user for hold in holds if hold.scope == legal_hold.PERSON}
		on_memberships = [hold for hold in holds if hold.reference_doctype == MEMBERSHIP_DOCTYPE]
		self._every_record = any(hold.scope == legal_hold.DOCUMENT_TYPE for hold in on_memberships)
		self._records = {hold.reference_name for hold in on_memberships if hold.scope == legal_hold.RECORD}

	def cover(self, row) -> bool:
		return self._every_record or row.user in self._users or row.name in self._records


def anonymous_user(record_name: str) -> str:
	"""Anonymous address of one record. It comes from the random record name, not from the e-mail."""
	return f"anonymized-{record_name}@{ANONYMOUS_DOMAIN}"


def anonymize_expired_memberships(now=None) -> dict:
	"""Anonymize every ended membership whose retention period is over. Safe to repeat."""
	now = get_datetime(now) if now else now_datetime()
	months = retention_months()
	cutoff = add_months(now, -months)
	holds = MembershipHolds()
	anonymized = skipped = 0
	last_name = ""
	while True:
		filters = {
			"status": ENDED,
			"ended_on": ("<=", cutoff),
			"anonymized_on": ("is", "not set"),
			"name": (">", last_name),
		}
		page = frappe.get_all(
			MEMBERSHIP_DOCTYPE,
			filters=filters,
			fields=["name", "user"],
			order_by="name asc",
			limit_page_length=PAGE_SIZE,
		)
		if not page:
			break
		for row in page:
			if holds.cover(row):
				skipped += 1
				continue
			_anonymize(row.name, now)
			anonymized += 1
		last_name = page[-1].name
	return {
		"anonymized": anonymized,
		"held": skipped,
		"retention_months": months,
		"cutoff": cutoff.isoformat(),
	}


def _anonymize(name: str, now) -> None:
	frappe.db.set_value(
		MEMBERSHIP_DOCTYPE,
		name,
		{
			"user": anonymous_user(name),
			"added_by": None,
			"owner": SYSTEM_USER,
			"modified_by": SYSTEM_USER,
			"anonymized_on": now,
		},
		update_modified=False,
	)
	frappe.db.delete("Version", {"ref_doctype": MEMBERSHIP_DOCTYPE, "docname": name})
