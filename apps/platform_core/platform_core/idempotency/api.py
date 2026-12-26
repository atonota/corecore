# SPDX-License-Identifier: MIT
"""HTTP method for the idempotency key cleanup (CC-P221, `contracts/idempotency.md` section 3).

No schedule runs the cleanup. A System Manager starts it by hand with a POST request.
"""

import frappe

from platform_core.idempotency import core

OPERATOR_ROLE = "System Manager"


@frappe.whitelist(methods=["POST"])  # nosemgrep: dev.security.fixtures.frappe-missing-permission
def purge_expired_keys() -> dict[str, int]:
	"""Delete the key rows whose 24-hour retention ended and return how many rows were deleted."""
	frappe.only_for(OPERATOR_ROLE)
	return {"removed": core.purge_expired()}
