"""Ask identity-sync for a team invitation preview (G-16, G-79).

Press never executes an invitation. The approval layer sends the execute request with the
`preview_digest` and its `approval_id` (contracts/identity_sync.openapi.yaml, `/v1/invitations`).
"""

import re

import frappe
import requests
from frappe import _
from werkzeug.exceptions import BadGateway, ServiceUnavailable

from press_tr.press_identity.deletion import service_token

CONNECT_TIMEOUT = 10
READ_TIMEOUT = 30
# contracts/identity_sync.openapi.yaml, `PreviewDigest`. The approval layer rejects any other value.
_PREVIEW_DIGEST = re.compile(r"[0-9a-f]{64}")


def preview_invitation(email: str, first_name: str, last_name: str, organization_id: str | None) -> dict:
	service_url = frappe.conf.identity_sync_url
	service_secret = frappe.conf.press_service_client_secret
	if not service_url or not service_secret or not organization_id:
		raise ServiceUnavailable(_("Configure the invitation service.", context="press_tr"))

	token = service_token(service_secret)
	try:
		response = requests.post(
			f"{service_url.rstrip('/')}/v1/invitations",
			headers={"Authorization": f"Bearer {token}"},
			json={
				"email": email,
				"first_name": first_name,
				"last_name": last_name,
				"organization_id": organization_id,
				"dry_run": True,
			},
			timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
			allow_redirects=False,
		)
		if response.status_code != 200:
			raise BadGateway()
		preview_body = response.json()
	except (requests.RequestException, ValueError):
		raise BadGateway() from None
	if (
		not isinstance(preview_body, dict)
		or not _is_preview_list(preview_body.get("previews"))
		or not _is_preview_digest(preview_body.get("preview_digest"))
		or not _is_preview_subject(preview_body)
	):
		raise BadGateway()
	# `subject` tells whether the address has an account. The customer does not get it (AJA-4097).
	return {"previews": preview_body["previews"], "preview_digest": preview_body["preview_digest"]}


def _is_preview_list(previews: object) -> bool:
	"""contracts/press_tr.openapi.yaml, `previews`: a list in which every item is an object."""
	return isinstance(previews, list) and all(isinstance(preview, dict) for preview in previews)


def _is_preview_digest(digest: object) -> bool:
	return isinstance(digest, str) and _PREVIEW_DIGEST.fullmatch(digest) is not None


def _is_preview_subject(preview_body: dict) -> bool:
	"""`subject` is required. It is null for a new user, otherwise a non-empty Keycloak id."""
	if "subject" not in preview_body:
		return False
	subject = preview_body["subject"]
	return subject is None or (isinstance(subject, str) and subject != "")
