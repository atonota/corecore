# SPDX-License-Identifier: AGPL-3.0
"""CC-P252 (G-34): find the sites that use more disk than their plan allows.

An operator starts the check by hand through ``press_tr.api.disk_quota.check_disk_quota``. No
scheduled job runs it.

The check reads Press's own usage data. The disk use of a site is ``public + private`` of its
latest "Site Usage" record, in MiB. Press counts the files the same way
(``press/press/doctype/site/site_usages.py``, ``update_disk_usages``, Press v0.154.1). The limit is
``max_storage_usage`` of the site's "Site Plan", also in MiB. A plan without a limit is skipped.
The check never changes a plan limit.

The first day of an overage is stored in a "PTR Disk Quota Overage" record named after the site.
The team gets one warning e-mail per overage. A site that is back under its limit loses the
record, so a later overage warns again. The report lists overages older than 14 days separately.

The check never suspends a site. An operator decides that.
"""

from datetime import date

from press_tr.outbound_email import messages

OVERAGE = "PTR Disk Quota Overage"
OPERATOR_ROLE = "System Manager"
EMAIL_KIND = "ptr_disk_quota_exceeded"
# An overage that started more than this many days ago is listed separately.
REPORT_AFTER_DAYS = 14
PAGE_SIZE = 100
MIB_PER_GB = 1024
OVERAGE_FIELDS = ("site", "team", "started_on", "warned_at")


def size_text(mib: int) -> str:
	"""Show a MiB size as gigabytes with a Turkish decimal comma, for example "5,9 GB"."""
	return f"{mib / MIB_PER_GB:.1f}".replace(".", ",") + " GB"


class FrappeDiskQuotaStore:
	"""Reads Press sites, usage and plans, and keeps the overage records, through Frappe."""

	def __init__(self, frappe_module):
		self.frappe = frappe_module

	def sites(self):
		"""Yield every site that is not archived, page by page."""
		last = None
		while True:
			filters = {"status": ["!=", "Archived"]}
			if last is not None:
				filters["name"] = [">", last]
			rows = self.frappe.get_all(
				"Site",
				filters=filters,
				fields=["name", "team", "plan"],
				order_by="name asc",
				limit=PAGE_SIZE,
			)
			yield from rows
			if len(rows) < PAGE_SIZE:
				return
			last = rows[-1]["name"]

	def storage_used(self, site: str) -> int | None:
		rows = self.frappe.get_all(
			"Site Usage",
			filters={"site": site},
			fields=["public", "private"],
			order_by="creation desc",
			limit=1,
		)
		if not rows:
			return None
		return int(rows[0]["public"] or 0) + int(rows[0]["private"] or 0)

	def storage_limit(self, plan: str | None) -> int:
		if not plan:
			return 0
		return int(self.frappe.db.get_value("Site Plan", plan, "max_storage_usage") or 0)

	def overage(self, site: str):
		"""Read the overage under a row lock, so two runs cannot both send the warning."""
		return self.frappe.db.get_value(OVERAGE, site, list(OVERAGE_FIELDS), as_dict=True, for_update=True)

	def open_overage(self, site: str, team: str | None, started_on: date, used: int, limit: int) -> bool:
		"""Store the first day of the overage. False when another run stored it first."""
		try:
			self.frappe.get_doc(
				{
					"doctype": OVERAGE,
					"site": site,
					"team": team,
					"started_on": started_on,
					"storage_used_mib": used,
					"storage_limit_mib": limit,
				}
			).insert()
		except self.frappe.DuplicateEntryError:
			return False
		return True

	def update_overage(self, site: str, values: dict) -> None:
		self.frappe.db.set_value(OVERAGE, site, values)

	def close_overage(self, site: str) -> None:
		# delete_doc checks the delete permission of the operator on this record.
		self.frappe.delete_doc(OVERAGE, site)


class DiskQuotaWarningMail:
	"""Sends the warning e-mail to the people Press writes to about the site."""

	def __init__(self, frappe_module, recipients_for):
		self.frappe = frappe_module
		self.recipients_for = recipients_for

	def send(self, site: str, used: int, limit: int) -> bool:
		recipients = self.recipients_for(site)
		if not recipients:
			return False
		prepared = messages.prepare(
			EMAIL_KIND,
			{"site_name": site, "used": size_text(used), "limit": size_text(limit)},
			translate=self.frappe._,
		)
		self.frappe.sendmail(
			recipients=recipients,
			subject=prepared["subject"],
			template=prepared["template"],
			args=prepared["args"],
			reference_doctype="Site",
			reference_name=site,
		)
		return True


class DiskQuotaCheck:
	"""Compare each site's disk use with its plan limit and warn each new overage once."""

	def __init__(self, store, mail, today: date, now, log_error):
		self.store = store
		self.mail = mail
		self.today = today
		self.now = now
		self.log_error = log_error

	def run(self) -> dict:
		report = {
			"checked": 0,
			"over_quota": [],
			"over_14_days": [],
			"warned": [],
			"warning_failed": [],
			"resolved": [],
		}
		for site in list(self.store.sites()):
			limit = self.store.storage_limit(site.get("plan"))
			used = self.store.storage_used(site["name"])
			if not limit or used is None:
				continue
			report["checked"] += 1
			self._check(site, used, limit, report)
		return report

	def _check(self, site: dict, used: int, limit: int, report: dict) -> None:
		name = site["name"]
		overage = self.store.overage(name)
		if used <= limit:
			if overage:
				self.store.close_overage(name)
				report["resolved"].append(name)
			return
		if not overage:
			if not self.store.open_overage(name, site.get("team"), self.today, used, limit):
				return
			overage = self.store.overage(name)
		else:
			self.store.update_overage(name, {"storage_used_mib": used, "storage_limit_mib": limit})
		if not overage.warned_at:
			self._warn(name, used, limit, report)
		started_on = overage.started_on
		if not isinstance(started_on, date):
			started_on = date.fromisoformat(str(started_on))
		days_over = (self.today - started_on).days
		row = {
			"site": name,
			"team": site.get("team"),
			"used_mib": used,
			"limit_mib": limit,
			"started_on": started_on.isoformat(),
			"days_over": days_over,
		}
		report["over_14_days" if days_over > REPORT_AFTER_DAYS else "over_quota"].append(row)

	def _warn(self, name: str, used: int, limit: int, report: dict) -> None:
		try:
			sent = self.mail.send(name, used, limit)
		except Exception:
			# The overage stays open without a warning time, so the next run tries again.
			self.log_error(name)
			sent = False
		if sent:
			self.store.update_overage(name, {"warned_at": self.now})
			report["warned"].append(name)
		else:
			report["warning_failed"].append(name)
