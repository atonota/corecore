# SPDX-License-Identifier: AGPL-3.0
"""Waiting payment count for the monitoring system (CC-P352).

Prometheus reads `press_tr.api.billing.pending_payment_metrics`. The text counts the "PTR Iyzico
Payment Record" rows that are still "Pending" and older than a set age. Such a payment stopped
midway: the customer left the iyzico form, or iyzico's notification never came.

Two site settings control the metric and its alert rule:

- `press_pending_payment_alert_minutes` is the age in whole minutes. The default is 60.
- `press_pending_payment_alert_count` is the alert threshold. The default is 0. The alert rule
  fires when the count is above it, so by default one old payment is enough.

A missing or wrong value falls back to its default. The text gives both values back, so the alert
rule reads the threshold from the same scrape. The text names no team, payment, token or amount.
Example: `press_tr_pending_payments 1`. The endpoint asks iyzico nothing and changes no record.
"""

from datetime import timedelta

import frappe

from press_tr.iyzico import PAYMENT_DOCTYPE

AGE_SETTING = "press_pending_payment_alert_minutes"
THRESHOLD_SETTING = "press_pending_payment_alert_count"
DEFAULT_AGE_MINUTES = 60
DEFAULT_THRESHOLD = 0
PENDING = "Pending"
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def whole_number(setting, default: int, minimum: int) -> int:
	"""Read a whole number setting. A number written as text counts. Anything else gives the default."""
	if isinstance(setting, bool):
		return default
	if isinstance(setting, str) and setting.strip().isdigit():
		setting = int(setting.strip())
	if not isinstance(setting, int) or setting < minimum:
		return default
	return setting


class PendingPaymentMetrics:
	"""Count the old waiting payments with one short query. The endpoint changes no record."""

	def __init__(self, settings=None):
		settings = frappe.conf if settings is None else settings
		self.age_minutes = whole_number(getattr(settings, AGE_SETTING, None), DEFAULT_AGE_MINUTES, 1)
		self.threshold = whole_number(getattr(settings, THRESHOLD_SETTING, None), DEFAULT_THRESHOLD, 0)

	def old_pending_count(self) -> int:
		cutoff = frappe.utils.now_datetime() - timedelta(minutes=self.age_minutes)
		return int(frappe.db.count(PAYMENT_DOCTYPE, {"status": PENDING, "creation": ["<", cutoff]}))

	def render(self) -> str:
		lines = [
			"# HELP press_tr_pending_payments Pending iyzico payments older than the set age.",
			"# TYPE press_tr_pending_payments gauge",
			f"press_tr_pending_payments {self.old_pending_count()}",
			"# HELP press_tr_pending_payments_age_seconds Age from which a Pending payment is counted.",
			"# TYPE press_tr_pending_payments_age_seconds gauge",
			f"press_tr_pending_payments_age_seconds {self.age_minutes * 60}",
			"# HELP press_tr_pending_payments_alert_threshold The alert fires above this count.",
			"# TYPE press_tr_pending_payments_alert_threshold gauge",
			f"press_tr_pending_payments_alert_threshold {self.threshold}",
		]
		return "\n".join(lines) + "\n"
