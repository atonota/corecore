"""Customer approval and bounded support access endpoints."""

import frappe
from frappe.rate_limiter import rate_limit

from press_tr.support import service, sla


@frappe.whitelist(methods=["POST"])
def request_access(site: str, reason: str, administrator: bool = False) -> dict:
	"""Request one site and one purpose. Customer approval is a separate operation."""
	frappe.only_for("Press Support Agent")
	if not frappe.has_permission("Support Access", ptype="create"):
		frappe.throw(
			frappe._("Valid customer consent is required for support access.", context="press_tr"),
			frappe.PermissionError,
		)
	return service.request_access(site, reason, administrator)


@frappe.whitelist(methods=["POST"])
def approve_access(name: str, allowed_for: str = "3") -> dict:
	"""Approve a pending request as its customer owner for a bounded number of hours."""
	doc = frappe.get_doc("Support Access", name, for_update=True)
	doc.check_permission("write")
	return service.approve_access(name, allowed_for)


@frappe.whitelist(methods=["POST"])
def revoke_access(name: str) -> dict:
	"""Withdraw customer consent so subsequent support reads are denied."""
	doc = frappe.get_doc("Support Access", name, for_update=True)
	doc.check_permission("write")
	return service.revoke_access(name)


@frappe.whitelist(methods=["POST"])
def site_status(name: str) -> dict:
	"""Read only the site's name and status and persist an audit entry."""
	frappe.only_for("Press Support Agent")
	doc = frappe.get_doc("Support Access", name, for_update=True)
	doc.check_permission("read")
	return service.site_status(name)


@frappe.whitelist(methods=["POST"])
def open_tenant_session(name: str) -> dict:
	"""Issue a single-use ticket for the consented tenant site. The opening is audited with its reason."""
	frappe.only_for("Press Support Agent")
	doc = frappe.get_doc("Support Access", name, for_update=True)
	doc.check_permission("read")
	return service.open_tenant_session(name)


# The tenant site calls the next two over the private network (O-55). They carry no Press session:
# the single-use ticket or the session key is the only credential and is bound to one site.
@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=30, seconds=60)
def redeem_tenant_session(ticket: str, site: str) -> dict:
	"""Exchange a ticket once for a session key bound to the same consent and site."""
	return service.redeem_tenant_session(ticket, site)


@frappe.whitelist(allow_guest=True, methods=["POST"])
# One tenant server checks every request of its support users, so this limit is higher.
# Many sites share one server and its address, so the counter is "<ip>:<site>" (AJA-3138).
@rate_limit(key="site", limit=1200, seconds=60)
def check_tenant_session(session_key: str, site: str) -> dict:
	"""Recheck the consent behind one open tenant support session."""
	return service.check_tenant_session(session_key, site)


# CC-P330: contract-bound support response time and service credit.
# Each team's contract lives in the Press site configuration under this key, keyed by team name.
SUPPORT_CONTRACTS_KEY = "ptr_support_contracts"


class SiteConfigContractSource:
	"""Reads one team's support contract from the Press site configuration."""

	def contract(self, team: str):
		contracts = (frappe.conf or {}).get(SUPPORT_CONTRACTS_KEY) or {}
		return contracts.get(team) if isinstance(contracts, dict) else None


def _sla_call(calculate):
	if frappe.session.user == "Guest":
		frappe.throw(
			frappe._("Sign in to read your support contract.", context="press_tr"), frappe.PermissionError
		)
	from press.utils import get_current_team

	# Press checks that the caller belongs to this team. A team reads only its own contract.
	team = get_current_team()
	try:
		return calculate(sla.SupportSlaService(SiteConfigContractSource()), team)
	except sla.MissingSupportContract:
		frappe.throw(
			frappe._("This team has no support contract.", context="press_tr"), frappe.DoesNotExistError
		)
	except ValueError:
		frappe.throw(
			frappe._("The support contract or the request values are not valid.", context="press_tr"),
			frappe.ValidationError,
		)


@frappe.whitelist(methods=["POST"])
def support_response_time(language: str, opened_at: str, answered_at: str) -> dict:
	"""Count only the minutes inside the contract's support window for this language."""
	return _sla_call(lambda service_, team: service_.response_time(team, language, opened_at, answered_at))


@frappe.whitelist(methods=["POST"])
def service_credit(outage_minutes: int) -> dict:
	"""Calculate the service credit of one outage under the team's contract, never above its cap."""
	return _sla_call(lambda service_, team: service_.service_credit(team, outage_minutes))
