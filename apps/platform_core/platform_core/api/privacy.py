# SPDX-License-Identifier: MIT
"""HTTP entry point for the KVKK personal data download request (G-97, AJA-2493).

Contract: `contracts/platform_core-identity.openapi.yaml`.
The person comes only from the session. A body that names a user is refused with 400.
"""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.identity import login_accounts, personal_data
from platform_core.identity.safe_errors import safe_errors
from platform_core.shell.http import require_session


# The service creates a request only for the session user. Unknown keys such as `user` are refused.
@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=3600, user_based=True, ip_based=False, methods=["POST"])
@safe_errors
def request_personal_data() -> dict:
	"""Ask for a copy of the signed-in user's personal data. Frappe mails the link to the user."""
	user = require_session()
	frappe.get_doc("User", user).check_permission("read")
	login_accounts.reject_parameters()
	return personal_data.request_download(user)
