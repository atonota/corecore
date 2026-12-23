# SPDX-License-Identifier: AGPL-3.0
import frappe

from press_tr.press_identity.customer import team_admin
from press_tr.site_setup import HEADER, CompanySiteSetup, PressSiteService, SetupRequests


@frappe.whitelist(methods=["POST"])
def request_company_site(company_name: str) -> dict:
	"""Open one company site for one request number of the team (CC-04).

	The `Idempotency-Key` header carries the request number. A repeated request returns the first
	site. The same number with another company name is refused.
	"""
	team = team_admin({"company_name"})
	return CompanySiteSetup(SetupRequests(), PressSiteService()).request_site(
		team=team.name, request_id=frappe.get_request_header(HEADER), company_name=company_name
	)
