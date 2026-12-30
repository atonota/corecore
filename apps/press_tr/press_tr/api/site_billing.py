# SPDX-License-Identifier: AGPL-3.0
"""CC-P359: a tenant site starts a credit payment of its team after the contract acceptance.

`platform_core.api.billing.start_payment` calls this endpoint with the `X-Site` and `X-Site-Token`
headers of the site. Press's own SaaS check (`press.saas.api.whitelist_saas_api`) proves the site
and makes the team user the session user. Then this endpoint checks the ticked contract box
(`press_tr.terms`), keeps the acceptance on the team record and only then asks Press for the payment
intent. Without the acceptance no intent is opened. The panel user's address comes from the site,
because the acceptance is proof of that person, not of the site server.

The direct SaaS route `create_payment_intent_for_buying_credits` is not open to sites any more
(`press_tr.press_identity.machine_routes`), so no site can skip this check.
"""

import functools
import ipaddress
import re

import frappe
from frappe.rate_limiter import rate_limit

from press_tr import terms

CURRENCY = re.compile(r"[A-Z]{3}")


class CurrencyMissingError(frappe.ValidationError):
	http_status_code = 503


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=600, seconds=3600)
def start_credit_payment(amount=None, terms_accepted=None, marketing_consent=None, client_ip=None) -> dict:
	"""Check and keep the acceptance of the payment texts, then open the credit payment intent."""
	team = _site_checked()()
	if not frappe.has_permission("Team", "read", doc=team):
		frappe.throw(frappe._("Not permitted", context="press_tr"), frappe.PermissionError)
	values = terms.acceptance(terms.PAYMENT_TEXTS, terms_accepted, marketing_consent)
	address = _client_address(client_ip)
	values = {name: address if name.endswith("_ip") else kept for name, kept in values.items()}
	currency = frappe.db.get_value("Team", team, "currency")
	if not isinstance(currency, str) or not CURRENCY.fullmatch(currency):
		raise CurrencyMissingError(frappe._("The team has no currency.", context="press_tr"))
	terms.save(team, values)

	from press.api.billing import create_payment_intent_for_buying_credits

	intent = create_payment_intent_for_buying_credits(amount)
	return {
		"client_secret": intent["client_secret"],
		"publishable_key": intent["publishable_key"],
		"currency": currency,
	}


@functools.cache
def _site_checked():
	"""Press's site check around a step that returns the team of the proven site. Built once."""
	from press.saas.api import whitelist_saas_api

	return whitelist_saas_api(lambda: frappe.local.team_name)


def _client_address(raw) -> str:
	"""The address of the panel user. Without a valid one the acceptance has no proof."""
	try:
		return str(ipaddress.ip_address(raw if isinstance(raw, str) else ""))
	except ValueError:
		raise terms.TermsNotAcceptedError(
			frappe._("The acceptance needs a web request.", context="press_tr")
		) from None
