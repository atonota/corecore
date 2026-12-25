# SPDX-License-Identifier: MIT
"""Custom domain endpoints of the panel (CC-74). Contract: contracts/platform_core-domains.openapi.yaml.

Only the company administrator (“Tenant Admin”) or a “System Manager” calls them. The role check comes
before the field check: a caller without the role gets 403, never 400.

Parameters are typed `object` (G-8). `domain_ownership.check_domain` validates the value itself.
"""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.net import domain_ownership

# Each confirm reads DNS through an outside service. Ten tries in ten minutes are enough for a person.
LIMIT = 10
WINDOW = 600


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=LIMIT, seconds=WINDOW, user_based=True, ip_based=False, methods=["POST"])
def request_domain_verification(domain: object = None) -> dict:
	"""Makes a temporary verification value for a custom domain and names the TXT record to create."""
	domain_ownership.require_admin()
	return domain_ownership.for_current_site().request(domain)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=LIMIT, seconds=WINDOW, user_based=True, ip_based=False, methods=["POST"])
def confirm_domain_verification(domain: object = None) -> dict:
	"""Reads the TXT record. The domain is bound to this site only if it holds the current value."""
	domain_ownership.require_admin()
	return domain_ownership.for_current_site().confirm(domain)
