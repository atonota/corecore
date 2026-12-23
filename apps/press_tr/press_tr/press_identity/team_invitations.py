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
