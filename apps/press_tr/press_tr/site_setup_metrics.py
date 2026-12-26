# SPDX-License-Identifier: AGPL-3.0
"""Site setup counts for the monitoring system (CC-P195).

Prometheus reads `press_tr.api.site_setup.site_setup_metrics`. The text counts the "PTR Site Setup
Request" rows by status and gives the age of the oldest open request. An open request has the
status Processing: it still runs or it stopped midway.

The text names no team, company, site or e-mail address. Only the fixed status names are labels,
so a stored value never becomes a label. Example: `press_tr_site_setup_requests{status="Failed"} 2`.
"""

import frappe
from frappe.utils import get_datetime, now_datetime

from press_tr.site_setup import DONE, PROCESSING, REQUEST_DOCTYPE

# The status a failed setup gets (CC-P189). The metric shows it from the start, so an alert
# rule never reads a missing series.
FAILED = "Failed"
STATUSES = (PROCESSING, DONE, FAILED)
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


class SetupMetrics:
	"""Read the counts with one short query per status. The endpoint changes no record."""

	def status_counts(self) -> dict[str, int]:
		return {status: int(frappe.db.count(REQUEST_DOCTYPE, {"status": status})) for status in STATUSES}

	def oldest_open_age_seconds(self) -> int:
		"""Age of the oldest Processing request in whole seconds. 0 when no request is open."""
		oldest = frappe.db.get_value(
			REQUEST_DOCTYPE, {"status": PROCESSING}, "creation", order_by="creation asc"
		)
		if not oldest:
			return 0
		return max(0, int((now_datetime() - get_datetime(oldest)).total_seconds()))

	def render(self) -> str:
		counts = self.status_counts()
		lines = [
			"# HELP press_tr_site_setup_requests Site setup requests by status.",
			"# TYPE press_tr_site_setup_requests gauge",
			*(f'press_tr_site_setup_requests{{status="{status}"}} {counts[status]}' for status in STATUSES),
			"# HELP press_tr_site_setup_oldest_open_age_seconds Age of the oldest Processing setup request.",
			"# TYPE press_tr_site_setup_oldest_open_age_seconds gauge",
			f"press_tr_site_setup_oldest_open_age_seconds {self.oldest_open_age_seconds()}",
		]
		return "\n".join(lines) + "\n"
