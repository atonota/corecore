# SPDX-License-Identifier: AGPL-3.0
"""CC-08: a single-use invitation link to one team for one email address.

The team owner or a team admin makes the invitation. Press returns the key once and keeps only its
SHA-256 digest, the team and the address. A signed-in person opens the link. Press accepts the key
only when all of these hold:

- the invitation is still "Pending",
- the session user has a Keycloak identity link. `identity.bind_identity` creates a link only for
  an email that Keycloak marked as verified,
- the email of the session user is the invited address.

The new Team Member row and the "Used" mark are written in the same request transaction. The
invitation row is locked first, so two requests with the same key cannot both use it. A refused
attempt changes nothing, so the invited person can still use the link.

CC-32: the team owner or a team admin lists the invitations of the own team and cancels a pending
one. The row is locked, marked "Cancelled" and keeps who cancelled it and when. `accept` takes
only a pending invitation, so the cancelled link opens no membership. Other invitations and the
current members do not change.
"""

import hashlib
import re
import secrets

import frappe
from frappe import _
from frappe.utils import now_datetime

from press_tr.press_identity.identity import IDENTITY_LINK, as_press_user

INVITATION = "PTR Team Invitation"
PENDING = "Pending"
USED = "Used"
CANCELLED = "Cancelled"
# The panel shows the newest invitations of one team. Older rows stay in the database.
LIST_LIMIT = 100
KEY_BYTES = 32
# `secrets.token_urlsafe(32)` gives 43 characters of the URL-safe base64 alphabet.
_KEY = re.compile(r"[A-Za-z0-9_-]{43}")


class TeamInvitations:
	"""Creates and redeems team invitations. Tests pass their own clock."""

	def __init__(self, clock=now_datetime):
		self._clock = clock

	def create(self, team: str, email: str) -> str:
		"""Store one invitation of `email` to `team`. Return the key. Press cannot show it again."""
		key = secrets.token_urlsafe(KEY_BYTES)
		# ignore-permissions: the customer method checked that the caller owns or administers the team.
		frappe.get_doc(
			{"doctype": INVITATION, "team": team, "email": email, "key_digest": _digest(key), "status": PENDING}
		).insert(ignore_permissions=True)
		return key

	def accept(self, key, user: str) -> str:
		"""Add `user` to the invited team and spend the invitation. Return the team name."""
		if not isinstance(key, str) or not _KEY.fullmatch(key):
			_refuse()
		invitation = frappe.db.get_value(
			INVITATION,
			{"key_digest": _digest(key)},
			["name", "team", "email", "status"],
			as_dict=True,
			for_update=True,
		)
		if not invitation or invitation.status != PENDING:
			_refuse()
		if not self._has_verified_address(user, invitation.email):
			_refuse()
		team = frappe.get_doc("Team", invitation.team, for_update=True)
		if not team.enabled:
			_refuse()
		if not any(member.user == user for member in team.team_members):
			# The owner context adds the member, as identity-sync provisioning does (api/identity.py).
			with as_press_user(team.user):
				team.create_user_for_member(email=user, skip_validations=True)
		frappe.db.set_value(
			INVITATION, invitation.name, {"status": USED, "used_by": user, "used_at": self._clock()}
		)
		return team.name

	def list(self, team: str) -> list[dict]:
		"""Return the newest invitations of `team`. The answer has no key and no key digest."""
		rows = frappe.get_all(
			INVITATION,
			filters={"team": team},
			fields=["name", "email", "status", "creation"],
			order_by="creation desc",
			limit=LIST_LIMIT,
		)
		return [
			{"invitation": row.name, "email": row.email, "status": row.status, "created_at": str(row.creation)}
			for row in rows
		]

	def cancel(self, team: str, invitation, user: str) -> dict:
		"""Cancel one pending invitation of `team`. Its link then adds no member."""
		if not isinstance(invitation, str) or not invitation:
			_refuse_cancel()
		row = frappe.db.get_value(
			INVITATION,
			{"name": invitation, "team": team},
			["name", "status"],
			as_dict=True,
			for_update=True,
		)
		# An invitation of another team gets the same answer as an unknown one.
		if not row or row.status != PENDING:
			_refuse_cancel()
		frappe.db.set_value(
			INVITATION, row.name, {"status": CANCELLED, "cancelled_by": user, "cancelled_at": self._clock()}
		)
		return {"invitation": row.name, "status": CANCELLED}

	@staticmethod
	def _has_verified_address(user: str, email: str) -> bool:
		if not frappe.db.exists(IDENTITY_LINK, {"user": user}):
			return False
		user_email = frappe.db.get_value("User", user, "email")
		return isinstance(user_email, str) and user_email.strip().lower() == email


def _digest(key: str) -> str:
	return hashlib.sha256(key.encode()).hexdigest()


def _refuse():
	# One answer for an unknown, used or foreign invitation. It does not tell which check failed.
	frappe.throw(_("This invitation link cannot be used.", context="press_tr"), frappe.PermissionError)


def _refuse_cancel():
	# One answer for an unknown, foreign, used or already cancelled invitation.
	frappe.throw(_("This invitation cannot be cancelled.", context="press_tr"), frappe.PermissionError)
