# SPDX-License-Identifier: MIT
"""Bulk email to an Email Group reaches only consenting recipients (CC-P711).

Frappe owns the consent data. This module keeps no store of its own:

- `Email Group Member.unsubscribed` marks a person who left one list.
- `Email Unsubscribe` marks a person who left one document or, with `global_unsubscribe`, all mail.
- The outbound block list of the site answers through the `notification_email_blocked` hook (CC-P243).

Frappe filters `Email Unsubscribe` only when it queues a message. `drop_withdrawn` closes the gap
after queueing: it removes the unsent recipient row of the address that left, so the Email Queue
loop never reaches it. Every read and delete uses the database of the current site only, so a
platform or tenant record never changes the recipients of another site.
"""

from email.utils import parseaddr

import frappe

from platform_core.notification_email import _email_blocked

GROUP = "Email Group"
MEMBER = "Email Group Member"
UNSUBSCRIBE = "Email Unsubscribe"
QUEUE = "Email Queue"
RECIPIENT = "Email Queue Recipient"
PENDING = ("Not Sent", "Partially Sent")


def _key(email) -> str:
	return parseaddr(email or "")[1].strip().casefold()


def _left(emails: list[str], group: str) -> set[str]:
	"""The addresses with a global or a list level `Email Unsubscribe` record."""
	if not emails:
		return set()
	# list-limit: at most one row per address asked for
	found = frappe.get_all(UNSUBSCRIBE, filters={"email": ("in", emails), "global_unsubscribe": 1}, pluck="email")
	# list-limit: at most one row per address asked for
	found += frappe.get_all(
		UNSUBSCRIBE,
		filters={"email": ("in", emails), "reference_doctype": GROUP, "reference_name": group},
		pluck="email",
	)
	return {_key(email) for email in found}


def group_recipients(group: str) -> list[str]:
	"""One address per person in `group` who is subscribed, did not leave and is not blocked."""
	# list-limit: every member of the group is a possible recipient
	members = frappe.get_all(MEMBER, filters={"email_group": group}, fields=["email", "unsubscribed"])
	unique: dict[str, str] = {}
	gone: set[str] = set()
	for member in members:
		key = _key(member.email)
		if key and member.unsubscribed:
			gone.add(key)
		elif key:
			unique.setdefault(key, member.email.strip())
	gone |= _left(list(unique.values()), group)
	return [email for key, email in unique.items() if key not in gone and not _email_blocked(email)]


def queue_group_email(group: str, *, subject: str, message: str) -> list[str]:
	"""Queue one message for the consenting members of `group` and return their addresses."""
	frappe.has_permission(GROUP, "read", doc=group, throw=True)
	recipients = group_recipients(group)
	if recipients:
		frappe.sendmail(
			recipients=recipients,
			subject=subject,
			message=message,
			reference_doctype=GROUP,
			reference_name=group,
			unsubscribe_message=frappe._("Unsubscribe from this list"),
		)
	return recipients


def drop_withdrawn(email: str, reference: tuple[str, str] | None = None) -> int:
	"""Remove the unsent queue rows of `email`. `reference` limits it to the mail of one document."""
	key = _key(email)
	if not key:
		return 0
	filters = {"status": ("in", PENDING)}
	if reference:
		filters |= {"reference_doctype": reference[0], "reference_name": reference[1]}
	# list-limit: only unsent queues, which Frappe sends and closes
	queues = frappe.get_all(QUEUE, filters=filters, pluck="name")
	if not queues:
		return 0
	# list-limit: the unsent rows of one address
	rows = frappe.get_all(
		RECIPIENT,
		parent_doctype=QUEUE,
		filters={"parent": ("in", queues), "status": ("!=", "Sent"), "recipient": ("like", f"%{key}%")},
		fields=["name", "recipient"],
	)
	names = [row.name for row in rows if _key(row.recipient) == key]
	if names:
		frappe.db.delete(RECIPIENT, {"name": ("in", names), "status": ("!=", "Sent")})
	return len(names)


def drop_after_unsubscribe(doc, method=None):
	"""`Email Unsubscribe` after_insert hook."""
	drop_withdrawn(doc.email, None if doc.global_unsubscribe else (doc.reference_doctype, doc.reference_name))


def drop_after_member_leaves(doc, method=None):
	"""`Email Group Member` on_update hook."""
	if doc.unsubscribed:
		drop_withdrawn(doc.email, (GROUP, doc.email_group))
