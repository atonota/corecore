# SPDX-License-Identifier: AGPL-3.0
"""CC-P764: in the withdrawal period the owner of a closed company downloads its site backups.

The data of a company is its site database and files. Press keeps them in an offsite Site Backup.
Only the Team owner may sign in after the closure, and guard_request lets that session reach only
this endpoint and logout. The endpoint checks the owner, the site's team and the period again,
records the request on the closure record and returns Press's expiring links to the latest full backup.
"""

import frappe
from frappe import _
from frappe.utils import now_datetime

from press_tr.press_identity.closure_periods import withdrawal_end

CLOSURE_DOCTYPE = "PTR Organization Closure"
DOWNLOAD_METHOD = "press_tr.press_identity.closure_download.get_backup_links"
# The customer edge opens the method only by its neutral name (request_policy.PUBLIC_NAMES).
DOWNLOAD_PATHS = frozenset(
	f"/api/{version}method/{name}"
	for version in ("", "v1/", "v2/")
	for name in (DOWNLOAD_METHOD, "account.closure_backup")
)
BACKUP_FILES = ("database", "private", "public")


def deny() -> None:
	frappe.throw(_("This organization is closed.", context="press_tr"), frappe.PermissionError)


def download_teams(user: str) -> set[str]:
	"""The closed teams that the person owns while their withdrawal period runs."""
	if not user or user in {"Guest", "Administrator"}:
		return set()
	# list-limit: the disabled teams one person owns.
	owned = frappe.get_all("Team", filters={"user": user, "enabled": 0}, pluck="name")
	return {team for team in owned if in_withdrawal(team)}


def in_withdrawal(team: str) -> bool:
	row = frappe.db.get_value(CLOSURE_DOCTYPE, {"team": team}, ["closed_at", "delete_on"], as_dict=True)
	return withdrawal_active(row)


def withdrawal_active(row) -> bool:
	if not row or not row.delete_on or not row.closed_at:
		return False
	try:
		return now_datetime() < withdrawal_end(row.closed_at)
	except frappe.ValidationError:
		return False


def allows_request(user: str) -> bool:
	"""guard_request: the owner's session reaches the download endpoint and nothing else."""
	request = getattr(frappe, "request", None)
	path = request.path.rstrip("/") if request is not None else ""
	return path in DOWNLOAD_PATHS and bool(download_teams(user))


def backup_to_download(site: str):
	"""The newest offsite backup of the site whose database and file archives are available."""
	# list-limit: the newest full backup of one site.
	rows = frappe.get_all(
		"Site Backup",
		filters={
			"site": site,
			"status": "Success",
			"offsite": 1,
			"with_files": 1,
			"files_availability": "Available",
			**{f"remote_{file}_file": ["is", "set"] for file in BACKUP_FILES},
		},
		fields=["name", *(f"remote_{file}_file" for file in BACKUP_FILES)],
		order_by="creation desc",
		limit=1,
	)
	backup = rows[0] if rows else None
	if backup is None or not all(getattr(backup, f"remote_{file}_file") for file in BACKUP_FILES):
		return None
	return backup


class ClosedSiteBackup:
	"""The owner may only download a closed site's backup during withdrawal.

	Press's standard Team permission ends when the Team is disabled. The closure
	grants this one operation, never general read access to Site or Remote File.
	"""

	def __init__(self, site: str):
		self.site = site

	def check_permission(self):
		"""Lock the team and its closure in reactivation order, then confirm the site's owner."""
		owner = frappe.session.user
		if not owner or owner in {"Guest", "Administrator"} or not isinstance(self.site, str) or not self.site:
			deny()
		team = frappe.db.get_value("Site", self.site, "team")
		if not team or team not in download_teams(owner):
			deny()
		current = frappe.db.get_value("Team", team, ["user", "enabled"], as_dict=True, for_update=True)
		if not current or current.user != owner or current.enabled != 0:
			deny()
		closure = frappe.db.get_value(
			CLOSURE_DOCTYPE, {"team": team}, ["name", "closed_at", "delete_on"], as_dict=True, for_update=True
		)
		if not withdrawal_active(closure):
			deny()
		if frappe.db.get_value("Site", self.site, "team", for_update=True) != team:
			deny()
		return closure


@frappe.whitelist(methods=["GET", "POST"])
def get_backup_links(site: str) -> dict:
	"""GET starts a browser request. Only POST issues expiring backup links."""
	from press_tr.press_identity.customer import signed_in_customer

	prepare = frappe.request.method == "GET"
	if prepare:
		from press_tr.press_identity.deletion import human_identity

		human_identity()
		if set(frappe.form_dict) - {"cmd", "site"}:
			deny()
	else:
		signed_in_customer({"site"})
	closed_site = ClosedSiteBackup(site)
	closure = closed_site.check_permission()
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	if prepare:
		from frappe.sessions import get_csrf_token

		return {"csrf_token": get_csrf_token()}
	backup = backup_to_download(site)
	if backup is None:
		frappe.throw(
			_("This site has no complete offsite backup yet. Contact support.", context="press_tr"),
			frappe.DoesNotExistError,
		)
	# The closure record keeps the request with its user and time. Press's own Site Activity log
	# checks Site permissions through the enabled team, so a closed team cannot write it.
	frappe.get_doc(CLOSURE_DOCTYPE, closure.name).add_comment(
		"Info", _("Backup download: {0} ({1})", context="press_tr").format(site, backup.name)
	)
	# Press Settings remote_link_expiry limits each link.
	files = {
		file: frappe.get_doc("Remote File", getattr(backup, f"remote_{file}_file")).make_download_link(
			log_activity=False
		)
		for file in BACKUP_FILES
	}
	return {"site": site, "backup": backup.name, "files": files}
