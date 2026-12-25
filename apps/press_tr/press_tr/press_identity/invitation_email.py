# SPDX-License-Identifier: AGPL-3.0
"""Send the team invitation e-mail to the invited address (CC-48).

The message carries the company name and a temporary panel link. The link holds only a random
token. The cache keeps the SHA-256 hash of that token with the team, the address and the preview
digest, and drops it after `LINK_LIFETIME_SECONDS`. Sending the message opens no membership: only the
approval layer executes the invitation (contracts/identity_sync.openapi.yaml, `/v1/invitations`).
"""

import hashlib
import json
import secrets
from urllib.parse import urlencode

import frappe
from frappe import _
from werkzeug.exceptions import ServiceUnavailable

from press_tr.outbound_email import messages

PANEL_SETTING = "platform_panel_url"
LINK_PATH = "/team-invitation"
LINK_LIFETIME_SECONDS = 72 * 3600
TEMPLATE = "invite_team_member"


def panel_url() -> str:
	"""Return the checked https panel address. A missing or plain http address stops the invitation."""
	configured = getattr(frappe.conf, PANEL_SETTING, None)
	try:
		return messages.check_link(configured).rstrip("/") if configured else _unavailable()
	except ValueError:
		return _unavailable()


def send_invitation_email(team, email: str, preview_digest: str, panel: str) -> None:
	"""Queue one message for `email` only. No copy goes to another address."""
	token = secrets.token_urlsafe(32)
	frappe.cache.setex(
		_cache_key(token),
		LINK_LIFETIME_SECONDS,
		json.dumps({"team": team.name, "email": email, "preview_digest": preview_digest}),
	)
	company = getattr(team, "team_title", None) or team.name
	prepared = messages.prepare(
		TEMPLATE,
		{"invited_by": company, "link": f"{panel}{LINK_PATH}?{urlencode({'token': token})}"},
		translate=frappe._,
	)
	frappe.sendmail(
		recipients=[email],
		subject=prepared["subject"],
		template=prepared["template"],
		args=prepared["args"],
		reference_doctype="Team",
		reference_name=team.name,
	)


def _cache_key(token: str) -> str:
	return frappe.cache.make_key(f"ptr:team-invite-link:{hashlib.sha256(token.encode()).hexdigest()}")


def _unavailable():
	# The message names the site config key. It never shows a value.
	raise ServiceUnavailable(
		_("Configure the invitation service: set {0}.", context="press_tr").format(PANEL_SETTING)
	)
