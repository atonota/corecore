# SPDX-License-Identifier: MIT
"""Retry only the failed recipients of a notification email event (CC-P712).

Contract: `contracts/platform_core-notification-deliveries.openapi.yaml`.

Each recipient of an event has its own Email Queue row. Its Message-Id is the delivery id of the
email record in `PLT Notification Delivery`. Frappe sets a row to "Error" after its own retry limit.
This service opens only such rows again with Frappe's `retry_sending`, so the same queue sends them.
A "Sent" row is never opened, so a recipient who got the message gets no second one.

Limit: at most `MAX_RETRIES` retries for one delivery, counted in `retry_count` of its record.
Backoff: retry n+1 waits `BASE_BACKOFF * 2**n` after the last try (`status_at`).
Nothing is scheduled. A caller starts the retry and a waiting recipient comes back with `retry_at`.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from typing import Any

from platform_core import notification_deliveries

MAX_RETRIES = 3
BASE_BACKOFF = datetime.timedelta(minutes=15)
RETRY_QUEUED = "EMAIL_RETRY_QUEUED"
RETRY_WAIT = "EMAIL_RETRY_BACKOFF"
RETRY_LIMIT = "EMAIL_RETRY_LIMIT"


class EmailRetryService:
	"""Queues again the failed email recipients of one event, within the limit and the backoff."""

	def __init__(self, *, deliveries: Any, queue: Any, clock: Callable[[], datetime.datetime]) -> None:
		self._deliveries = deliveries
		self._queue = queue
		self._clock = clock

	def retry_failed(self, event_key: str) -> dict[str, list]:
		now = self._clock()
		outcome: dict[str, list] = {"retried": [], "waiting": [], "exhausted": []}
		for row in self._deliveries.for_event(event_key, notification_deliveries.EMAIL):
			queue_name = self._queue.failed_queue(row["delivery_id"])
			if queue_name is None:
				continue
			count = row.get("retry_count") or 0
			if count >= MAX_RETRIES:
				self._mark_failed(row, RETRY_LIMIT)
				outcome["exhausted"].append(row["recipient"])
				continue
			retry_at = row["status_at"] + BASE_BACKOFF * 2**count
			if now < retry_at:
				self._mark_failed(row, RETRY_WAIT)
				outcome["waiting"].append({"recipient": row["recipient"], "retry_at": retry_at.isoformat()})
				continue
			self._queue.reopen(queue_name)
			self._deliveries.update(
				row["name"],
				{
					"status": notification_deliveries.UNKNOWN,
					"reason_code": RETRY_QUEUED,
					"retry_count": count + 1,
					"status_at": now,
				},
			)
			outcome["retried"].append(row["recipient"])
		return outcome

	def _mark_failed(self, row: dict, reason_code: str) -> None:
		"""The row failed. `status_at` keeps the last try, so the backoff does not restart."""
		self._deliveries.update(row["name"], {"status": notification_deliveries.FAILED, "reason_code": reason_code})


class FrappeEmailQueue:
	"""Frappe's own Email Queue. Only a row in "Error" is opened again."""

	def failed_queue(self, message_id: str) -> str | None:
		import frappe

		return frappe.db.get_value("Email Queue", {"message_id": message_id, "status": "Error"}, "name")

	def reopen(self, name: str) -> None:
		# Frappe checks the caller's Email Queue permission and opens only a row in "Error".
		from frappe.email.doctype.email_queue.email_queue import retry_sending

		retry_sending([name])


def _site_now() -> datetime.datetime:
	from frappe.utils import now_datetime

	return now_datetime()


def site_email_retry() -> EmailRetryService:
	"""The retry service of the open site."""
	return EmailRetryService(
		deliveries=notification_deliveries.FrappeDeliveryStore(), queue=FrappeEmailQueue(), clock=_site_now
	)
