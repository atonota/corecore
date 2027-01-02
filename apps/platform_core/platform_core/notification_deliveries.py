# SPDX-License-Identifier: MIT
"""The delivery result of each notification on each channel (CC-P433).

Contract: `contracts/platform_core-notification-deliveries.openapi.yaml`.

One `PLT Notification Delivery` record holds one channel of one notification: the event key, the
delivery id, the channel, the recipient, the company, the status, the reason code and the times.
It never keeps the subject or the text. The text stays in the channel's own store, such as
Frappe's Notification Log or Email Queue. A repeat on the same channel writes no second record.

`Delivered` means the message reached the recipient: an in-app row in the inbox, or a delivery
receipt of the provider. `Sent` means the provider accepted it and no receipt came. `Failed`
means it did not leave. `Unknown` means the channel gave no answer.

The retention rule `notification_delivery` sets `expires_on`. The list hides an expired record and
Frappe's own Log Settings clean-up removes it. This app adds no scheduled job.

Only Administrator, a "System Manager" or a "Tenant Admin" reads the list. A company record shows
only to an administrator of that company: their "Company" user permissions and default company.
A record without a company names a person of an unknown company. On a site with more than one
company only Administrator reads it. The DocType grants no role, so Desk lists stay closed too.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable, Mapping, Sequence
from typing import Any

DOCTYPE = "PLT Notification Delivery"
TRANSLATION_CONTEXT = "platform_core.notification"
RETENTION_RECORD_TYPE = "notification_delivery"
DELIVERED, SENT, FAILED, UNKNOWN = "Delivered", "Sent", "Failed", "Unknown"
STATUSES = (DELIVERED, SENT, FAILED, UNKNOWN)
IN_APP, EMAIL, WEB_PUSH, SMS = "in_app", "email", "web_push", "sms"
CHANNELS = (IN_APP, EMAIL, WEB_PUSH, SMS)
REASON_NO_ANSWER = "CHANNEL_NO_ANSWER"
MANAGER_ROLES = frozenset({"System Manager", "Tenant Admin"})
DEFAULT_PAGE_LENGTH, MAX_PAGE_LENGTH, MAX_NAME = 20, 100, 140
TIME_COLUMNS = ("sent_at", "status_at", "expires_on")
COLUMNS = ("name", "event_key", "delivery_id", "channel", "recipient", "company", "status", "reason_code", *TIME_COLUMNS)


class DeliveryAccessDeniedError(PermissionError):
	"""The caller is not a company administrator of this site."""


class InvalidDeliveryQueryError(ValueError):
	"""A filter or a page value is not valid."""


def _filter(raw: object, field: str, choices: Sequence[str] | None = None) -> str | None:
	"""An optional filter value. `choices` lists the allowed values when there is a list."""
	if raw in (None, ""):
		return None
	if not isinstance(raw, str) or len(raw) > MAX_NAME or (choices is not None and raw not in choices):
		raise InvalidDeliveryQueryError(f"{field} is not valid")
	return raw.strip()


def _whole(raw: object, field: str, default: int, low: int, high: int | None) -> int:
	if raw in (None, ""):
		return default
	try:
		number = None if isinstance(raw, bool) else int(raw)
	except (TypeError, ValueError):
		number = None
	if number is None or number < low or (high is not None and number > high):
		raise InvalidDeliveryQueryError(f"{field} is not a whole number in range")
	return number


def _text(moment: Any) -> str | None:
	if isinstance(moment, datetime.datetime):
		return moment.replace(microsecond=0).isoformat(sep=" ")
	if isinstance(moment, datetime.date):
		return moment.isoformat()
	return str(moment) if moment not in (None, "") else None


def _row(row: Mapping[str, Any]) -> dict[str, str | None]:
	"""One record for the reply. An empty value is null and a time is text."""
	return {
		column: _text(row.get(column)) if column in TIME_COLUMNS else (row.get(column) or None)
		for column in COLUMNS
	}


class NotificationDeliveryLog:
	"""Writes the result of one channel of one notification. Channels call it after each try."""

	def __init__(self, *, store: Any, retention: Any, clock: Callable[[], datetime.datetime]) -> None:
		self._store = store
		self._retention = retention
		self._clock = clock

	def record(self, *, event_key, delivery_id, channel, recipient, status, company=None, reason_code=None) -> str:
		"""Save the result. A repeat of the delivery id on the channel updates the same record."""
		if channel not in CHANNELS:
			raise ValueError(f"Unknown channel {channel!r}")
		if status not in STATUSES:
			raise ValueError(f"Unknown status {status!r}")
		now = self._clock()
		name = self._store.find(delivery_id, channel)
		if name is not None:
			self._store.update(name, {"status": status, "reason_code": reason_code, "status_at": now})
			return name
		rule = self._retention.rule(RETENTION_RECORD_TYPE)
		expires_on = now.date() + datetime.timedelta(days=rule["days"])
		return self._store.insert(
			dict(
				event_key=event_key, delivery_id=delivery_id, channel=channel, recipient=recipient,
				company=(company or "").strip(), status=status, reason_code=reason_code, sent_at=now,
				status_at=now, expires_on=expires_on, legal_basis=rule["legal_basis"],
			)
		)  # fmt: skip

	def record_receipt(
		self, *, delivery_id: str, channel: str, delivered: bool, reason_code: str | None = None
	) -> bool:
		"""A delivery receipt of the provider. Return False when no record has the delivery id."""
		name = self._store.find(delivery_id, channel)
		if name is None:
			return False
		status = DELIVERED if delivered else FAILED
		self._store.update(
			name,
			{"status": status, "reason_code": None if delivered else reason_code, "status_at": self._clock()},
		)
		return True


class SafeDeliveryLog:
	"""A delivery log that never breaks a notification which already left (CC-P433).

	The channel accepted the message before the record is written. If the record cannot be saved,
	the write is rolled back to its own savepoint and the error type goes to the Error Log. The
	other channels go on, and no retry sends the message again. After a deadlock the database has
	dropped the savepoint, so the rollback raises and the caller's transaction fails as a whole.
	"""

	SAVEPOINT = "notification_delivery_log"

	def __init__(self, log: NotificationDeliveryLog, runtime: Any = None) -> None:
		self._log = log
		self._runtime = runtime

	def record(self, **delivery: Any) -> str | None:
		frappe = _frappe(self._runtime)
		messages = list(getattr(frappe.local, "message_log", None) or [])
		frappe.db.savepoint(self.SAVEPOINT)
		try:
			return self._log.record(**delivery)
		except Exception as failure:
			frappe.db.rollback(save_point=self.SAVEPOINT)
			# The notification itself succeeded, so its caller gets no error text.
			frappe.local.message_log = messages
			frappe.log_error(
				title=frappe._("The notification delivery record could not be saved.", context=TRANSLATION_CONTEXT),
				# Only the error type: Frappe's own traceback would hold the recipient and the event key.
				message=type(failure).__name__,
			)
			return None

	def record_receipt(self, **receipt: Any) -> bool:
		return self._log.record_receipt(**receipt)


class NotificationDeliveryReader:
	"""A page of delivery records for a company administrator of the open site."""

	def __init__(self, *, store: Any, user: str, roles: Sequence[str], companies: Callable, today: datetime.date):
		self._store = store
		self._user = user
		self._roles = set(roles)
		self._companies = companies
		self._today = today

	def _scope(self) -> list[str] | None:
		"""The companies the caller reads. None means every company and only Administrator gets it."""
		if self._user == "Administrator":
			return None
		if not self._user or self._user == "Guest" or not self._roles & MANAGER_ROLES:
			raise DeliveryAccessDeniedError("Only a company administrator reads notification deliveries.")
		return [company for company in self._companies(self._user) if company]

	def list_page(self, *, event_key=None, channel=None, status=None, start=0, page_length=None) -> dict:
		companies = self._scope()
		wanted = {
			"event_key": _filter(event_key, "event_key"),
			"channel": _filter(channel, "channel", CHANNELS),
			"status": _filter(status, "status", STATUSES),
		}
		filters = {field: wanted_value for field, wanted_value in wanted.items() if wanted_value}
		first = _whole(start, "start", 0, 0, None)
		length = _whole(page_length, "page_length", DEFAULT_PAGE_LENGTH, 1, MAX_PAGE_LENGTH)
		rows = self._store.fetch(filters, companies, self._today, first, length + 1)
		return {
			"deliveries": [_row(row) for row in rows[:length]],
			"start": first,
			"page_length": length,
			"has_more": len(rows) > length,
		}


def purge_expired(store: Any, *, today: datetime.date) -> int:
	"""Remove the records whose retention period ended before `today`. Return the count."""
	return store.delete_expired(today)


def _frappe(runtime: Any = None) -> Any:
	if runtime is not None:
		return runtime
	import frappe

	return frappe


class FrappeDeliveryStore:
	"""The delivery records in the site database. Callers check permissions first."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime

	def find(self, delivery_id: str, channel: str) -> str | None:
		return _frappe(self._runtime).db.get_value(
			DOCTYPE, {"delivery_id": delivery_id, "channel": channel}, "name"
		)

	def insert(self, values: Mapping[str, Any]) -> str:
		doc = _frappe(self._runtime).get_doc({"doctype": DOCTYPE, **values})
		# ignore-permissions: only the notification channels write here, never an endpoint. The DocType has no create right.
		doc.insert(ignore_permissions=True)
		return doc.name

	def update(self, name: str, values: Mapping[str, Any]) -> None:
		_frappe(self._runtime).db.set_value(DOCTYPE, name, dict(values))

	def for_event(self, event_key: str, channel: str) -> list[dict[str, Any]]:
		"""The records of one event on one channel, for the email retry (CC-P712)."""
		return _frappe(self._runtime).get_all(
			DOCTYPE,
			filters={"event_key": event_key, "channel": channel},
			fields=["name", "delivery_id", "recipient", "retry_count", "status_at"],
		)

	def _has_one_company(self) -> bool:
		"""With a single company a record without a company cannot belong to another company."""
		database = _frappe(self._runtime).db
		return not database.exists("DocType", "Company") or database.count("Company") <= 1

	def fetch(self, filters, companies, today, start, limit):
		conditions: list[list[Any]] = [[field, "=", wanted] for field, wanted in filters.items()]
		conditions.append(["expires_on", ">=", today])
		or_conditions = None
		if companies is not None:
			or_conditions = [["company", "in", list(companies)]] if companies else []
			if self._has_one_company():
				or_conditions.append(["company", "is", "not set"])
			if not or_conditions:
				return []
		# get_all skips the DocType permission: the reader checked the role and narrows the companies.
		return _frappe(self._runtime).get_all(
			DOCTYPE,
			filters=conditions,
			or_filters=or_conditions,
			fields=list(COLUMNS),
			order_by="sent_at desc, name desc",
			start=start,
			limit=limit,
		)

	def delete_expired(self, today: datetime.date) -> int:
		frappe = _frappe(self._runtime)
		expired = {"expires_on": ["<", today]}
		count = frappe.db.count(DOCTYPE, expired)
		if count:
			frappe.db.delete(DOCTYPE, expired)
		return count


def _site_now() -> datetime.datetime:
	from frappe.utils import now_datetime

	return now_datetime()


def site_delivery_log(runtime: Any = None) -> SafeDeliveryLog:
	"""The delivery log of the open site, with the tenant's retention rules."""
	from platform_core.privacy.retention_rules import TenantRetentionPolicy

	log = NotificationDeliveryLog(
		store=FrappeDeliveryStore(runtime), retention=TenantRetentionPolicy(), clock=_site_now
	)
	return SafeDeliveryLog(log, runtime)


def record_company(record: tuple[str, str] | None, runtime: Any = None) -> str | None:
	"""The company of the notification's record, when its type has a `company` field."""
	if record is None:
		return None
	frappe = _frappe(runtime)
	doctype, docname = record
	try:
		if not frappe.get_meta(doctype).has_field("company"):
			return None
	except frappe.DoesNotExistError:
		return None
	company = frappe.db.get_value(doctype, docname, "company")
	return company if isinstance(company, str) else None
