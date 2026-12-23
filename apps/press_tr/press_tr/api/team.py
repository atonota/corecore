# SPDX-License-Identifier: AGPL-3.0
import frappe
from frappe import _

from press_tr.press_identity.customer import limit_user_requests, team_admin
from press_tr.press_identity.disposable_email import reject_disposable
from press_tr.press_identity.invitation_email import panel_url, send_invitation_email
from press_tr.press_identity.invitations import preview_invitation

MAX_NAME_LENGTH = 150
# The same limits as the `Email` schema of contracts/identity_sync.openapi.yaml.
MAX_LOCAL_PART = 64
MAX_DOMAIN = 189
# AJA-4097: every preview costs one Keycloak and one identity-sync request. identity-sync counts
# all of Press as one address, so one customer must not use up the shared limit.
INVITE_LIMIT = 20
INVITE_LIMIT_SECONDS = 3600


@frappe.whitelist(methods=["POST"])
def invite(email: str, first_name: str = "", last_name: str = "") -> dict:
	# G-16, G-79: Press's own e-mail keyed invitation stays closed. identity-sync previews the
	# invitation here. Only the approval layer executes it (contracts/identity_sync.openapi.yaml).
	# CC-48: the invited address gets one e-mail with the company name and a temporary link.
	team = team_admin({"email", "first_name", "last_name"})
	limit_user_requests("press_tr.api.team.invite", INVITE_LIMIT, INVITE_LIMIT_SECONDS)
	email = _valid_email(email)
	reject_disposable(email)
	names = [first_name, last_name]
	if not all(isinstance(name, str) and len(name) <= MAX_NAME_LENGTH for name in names):
		frappe.throw(_("The name is too long.", context="press_tr"), frappe.ValidationError)
	panel = panel_url()
	organization_id = getattr(team, "custom_ptr_keycloak_org_id", None)
	preview = preview_invitation(email, first_name.strip(), last_name.strip(), organization_id)
	send_invitation_email(team, email, preview["preview_digest"], panel)
	return preview


def _valid_email(email) -> str:
	if isinstance(email, str):
		email = email.strip().lower()
		local, at, domain = email.partition("@")
		if (
			at
			and 1 <= len(local) <= MAX_LOCAL_PART
			and 1 <= len(domain) <= MAX_DOMAIN
			and "@" not in domain
			and not any(character.isspace() for character in email)
		):
			return email
	frappe.throw(_("Enter a valid email address.", context="press_tr"), frappe.ValidationError)
