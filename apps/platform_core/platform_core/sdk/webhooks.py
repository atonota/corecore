# SPDX-License-Identifier: MIT
"""Signed JSON deliveries for site modules using the Standard Webhooks wire format.

Stored subscriptions (CC-P241, contract `contracts/platform_core-webhooks.openapi.yaml`):

- A subscription is a `PLT Event Subscription` record. Its receiver address passes the request
  forgery guard of `platform_core.net.safe_fetch` before it is stored.
- `publish_event` only queues one background job per matching subscription. The request that
  publishes does not wait for any receiver.
- Each job makes one try. A failed try queues the next try as a new job, so no worker sleeps.
- After `MAX_ATTEMPTS` failed tries the notification becomes a `PLT Undelivered Event` record.
  Only a manual redelivery (`EventDelivery.redeliver`) sends it again. Nothing retries on a schedule.
"""

import base64
import datetime
import hmac
import json
import re
import secrets
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from uuid import uuid4

from platform_core.net.safe_fetch import FetchError, check_url, resolve_addresses
from platform_core.notification_email import choose_locale
from platform_core.sdk.event_contracts import (
	BusinessEventEnvelope,
	EventConsumerContract,
	EventPermissionError,
	InvalidEventEnvelopeError,
	TenantMismatchError,
	validate_envelope_fields,
)

_MACHINE_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")


def _record_for_review(delivery_id: str, status: int | None):
	import frappe

	frappe.log_error(
		title=frappe._("Review the webhook delivery", context="platform_core.sdk"),
		message=f"Delivery ID: {delivery_id}\nNot delivered after 3 attempts. HTTP: {status or 'no response'}",
	)


def _require_machine_code(code_text: str, field_label: str) -> str:
	if not isinstance(code_text, str) or not _MACHINE_CODE.fullmatch(code_text):
		raise ValueError(f"Expected an ASCII machine code for {field_label}")
	return code_text


def _default_translate(message: str, *, lang: str | None = None, context: str | None = None) -> str:
	frappe_module = sys.modules.get("frappe")
	translator = getattr(frappe_module, "_", None) if frappe_module is not None else None
	if not callable(translator):
		return message
	if context is not None:
		return translator(message, lang=lang, context=context)
	return translator(message, lang=lang)


def _active_tenant_language() -> str | None:
	frappe_module = sys.modules.get("frappe")
	if frappe_module is None:
		return None
	local = getattr(frappe_module, "local", None)
	if not getattr(local, "site", None):
		return getattr(local, "lang", None)
	database = getattr(frappe_module, "db", None)
	get_single = getattr(database, "get_single_value", None)
	if callable(get_single):
		try:
			configured = get_single("System Settings", "language")
		except (AttributeError, LookupError, RuntimeError):
			configured = None
		if isinstance(configured, str) and configured.strip():
			return configured
	return getattr(local, "lang", None)


def _check_active_site_tenant(tenant_name: str) -> None:
	if not tenant_name:
		return
	frappe_module = sys.modules.get("frappe")
	active_site = getattr(getattr(frappe_module, "local", None), "site", None) if frappe_module is not None else None
	if isinstance(active_site, str) and active_site and tenant_name != active_site:
		raise TenantMismatchError("Event tenant does not match the active Frappe site.")


@dataclass(frozen=True, slots=True)
class EventPayload:
	"""Structured webhook event whose machine codes remain in English across locales."""

	event: str
	status: str = ""
	code: str = ""
	details: Mapping[str, object] = field(default_factory=dict)
	message: str = ""
	context: str | None = None
	producer: str = ""
	event_id: str = ""
	version: str = ""
	tenant: str = ""

	def __post_init__(self) -> None:
		_require_machine_code(self.event, "event")
		if self.status:
			_require_machine_code(self.status, "status")
		if self.code:
			_require_machine_code(self.code, "code")
		if not isinstance(self.details, Mapping):
			raise ValueError("Expected a mapping for event details")
		if any((self.producer, self.event_id, self.version, self.tenant)):
			validate_envelope_fields(
				event=self.event,
				producer=self.producer,
				event_id=self.event_id,
				version=self.version,
				tenant=self.tenant,
			)

	@classmethod
	def from_envelope(
		cls,
		envelope: BusinessEventEnvelope,
		*,
		status: str = "",
		code: str = "",
		message: str = "",
		context: str | None = None,
	) -> EventPayload:
		"""Build a signed-delivery EventPayload from a validated BusinessEventEnvelope."""
		return cls(
			event=envelope.event,
			status=status,
			code=code,
			details=envelope.fields,
			message=message,
			context=context,
			producer=envelope.producer,
			event_id=envelope.event_id,
			version=envelope.version,
			tenant=envelope.tenant,
		)

	def to_bytes(self, locale: str, *, translate=None) -> bytes:
		"""Serialize the JSON event body without translating machine codes."""
		envelope: dict[str, object] = {"type": self.event}
		if self.producer:
			envelope["producer"] = self.producer
			envelope["event_id"] = self.event_id
			envelope["version"] = self.version
			envelope["tenant"] = self.tenant
		if self.code:
			envelope["code"] = self.code
		if self.status:
			envelope["status"] = self.status
		envelope["data"] = dict(self.details)
		if self.message:
			translator = _default_translate if translate is None else translate
			if self.context is not None:
				envelope["message"] = translator(self.message, lang=locale, context=self.context)
			else:
				envelope["message"] = translator(self.message, lang=locale)
		return json.dumps(envelope, ensure_ascii=False).encode("utf-8")


class WebhookSender:
	"""Use a separate raw signing key for each site's receiving endpoint."""

	def __init__(
		self,
		key: bytes,
		*,
		language: str | None = None,
		tenant_language: str | None = None,
		translate=None,
		request=None,
		wait=time.sleep,
		review=_record_for_review,
	):
		if not isinstance(key, bytes) or len(key) < 32:
			raise ValueError("A signing key of at least 32 bytes is required")
		if request is None:
			from platform_core.net.safe_fetch import request

		self._key = key
		self._language = language
		self._tenant_language = tenant_language
		self._translate = translate
		self._request = request
		self._wait = wait
		self._review = review

	def resolve_language(self, language: str | None = None) -> str:
		"""Select the `Content-Language` header locale via `notification_email.choose_locale`."""
		preferred = self._language if language is None else language
		fallback_tenant = (
			_active_tenant_language() if self._tenant_language is None else self._tenant_language
		)
		return choose_locale(preferred, fallback_tenant)

	def send(self, url: str, body: bytes | EventPayload, *, language: str | None = None):
		"""Sign the exact JSON bytes sent over HTTPS and return the transport response."""
		locale = self.resolve_language(language)
		if isinstance(body, EventPayload):
			payload_bytes = body.to_bytes(locale, translate=self._translate)
		elif isinstance(body, bytes) and body:
			payload_bytes = body
		else:
			raise ValueError("Expected a non-empty JSON body as bytes")
		delivery_id = str(uuid4())
		backoff = (1, 2)
		for attempt in range(len(backoff) + 1):
			if attempt:
				self._wait(backoff[attempt - 1])
			try:
				response = self._attempt(url, payload_bytes, delivery_id, locale)
			except FetchError:
				if attempt == len(backoff):
					self._review(delivery_id, None)
					raise
				continue
			if 200 <= response.status_code < 300:
				return response
		self._review(delivery_id, response.status_code)
		return response

	def deliver_once(self, url: str, body: bytes, delivery_id: str) -> int:
		"""Make one signed try without waiting. Return the HTTP status, or 0 when no answer came."""
		try:
			return self._attempt(url, body, delivery_id, self.resolve_language()).status_code
		except FetchError:
			return 0

	def _attempt(self, url: str, body: bytes, delivery_id: str, locale: str):
		timestamp = str(int(time.time()))
		message = f"{delivery_id}.{timestamp}.".encode("ascii") + body
		signature = base64.b64encode(hmac.digest(self._key, message, "sha256")).decode("ascii")
		return self._request(
			"POST",
			url,
			body=body,
			headers={
				"Content-Type": "application/json",
				"Content-Language": locale,
				"webhook-id": delivery_id,
				"webhook-timestamp": timestamp,
				"webhook-signature": f"v1,{signature}",
			},
		)


@dataclass(frozen=True)
class EventSubscription:
	"""One receiver of one event name for one company. The key belongs to this receiver only."""

	event: str
	company: str
	url: str
	key: bytes = field(repr=False)
	language: str | None = None


class EventPublisher:
	"""Deliver an event only to the subscriptions of the same event name and the same company."""

	def __init__(
		self,
		subscriptions,
		*,
		tenant_language: str | None = None,
		translate=None,
		request=None,
		sender_factory=WebhookSender,
	):
		self._subscriptions = tuple(subscriptions)
		self._tenant_language = tenant_language
		self._translate = translate
		self._request = request
		self._sender_factory = sender_factory

	def matching(self, event: str, company: str) -> list[EventSubscription]:
		"""Look up the event name and the company together. Both must match exactly."""
		if not isinstance(event, str) or not event:
			raise ValueError("An event name is required")
		if not isinstance(company, str) or not company:
			raise ValueError("A company is required")
		return [s for s in self._subscriptions if s.event == event and s.company == company]

	def _build_sender(self, subscription: EventSubscription):
		if self._sender_factory is WebhookSender:
			return WebhookSender(
				subscription.key,
				language=subscription.language,
				tenant_language=self._tenant_language,
				translate=self._translate,
				request=self._request,
			)
		return self._sender_factory(subscription.key, request=self._request)

	def publish(
		self,
		event: str,
		company: str,
		body: bytes | EventPayload,
		*,
		language: str | None = None,
	) -> list:
		"""Send one signed delivery to each matching receiver and return the transport responses."""
		matched = self.matching(event, company)
		if isinstance(body, EventPayload):
			if body.event != event:
				raise ValueError("The payload event must match the published event name")
			_check_active_site_tenant(body.tenant)
		responses = []
		for subscription in matched:
			sender = self._build_sender(subscription)
			target_language = subscription.language if language is None else language
			if isinstance(sender, WebhookSender):
				responses.append(sender.send(subscription.url, body, language=target_language))
			else:
				fallback = (
					_active_tenant_language()
					if self._tenant_language is None
					else self._tenant_language
				)
				resolved = choose_locale(target_language, fallback)
				raw_bytes = (
					body.to_bytes(resolved, translate=self._translate)
					if isinstance(body, EventPayload)
					else body
				)
				responses.append(sender.send(subscription.url, raw_bytes))
		return responses


SUBSCRIPTION_DOCTYPE = "PLT Event Subscription"
UNDELIVERED_DOCTYPE = "PLT Undelivered Event"
DELIVERY_JOB = "platform_core.sdk.webhooks.run_delivery"
REDELIVERY_JOB = "platform_core.sdk.webhooks.run_redelivery"
MAX_ATTEMPTS = 3
SIGNING_KEY_PREFIX = "whsec_"
SECRET_BYTES = 32
MAX_NAME_LENGTH = 140
MAX_URL_LENGTH = 2000
# A redelivery job that has not finished after this time is taken as lost. Its record may be queued again.
REDELIVERY_CLAIM_TIMEOUT = datetime.timedelta(minutes=15)
# Status values of a `PLT Undelivered Event` record.
PENDING = "Pending"
QUEUED = "Queued"
REDELIVERED = "Redelivered"


class TargetRefusedError(ValueError):
	"""The receiver address is not a public HTTPS address. The message never repeats the address."""


class SubscriptionFieldError(ValueError):
	"""An event name, company or address is missing or too long."""


class UndeliveredNotFoundError(LookupError):
	"""No stored undelivered notification has this name."""


class AlreadyQueuedError(RuntimeError):
	"""The stored notification is already queued or already redelivered."""


def check_target(url: object) -> str:
	"""Return the address when it may receive notifications. Raise `TargetRefusedError` otherwise.

	The address must be plain HTTPS. Its host must be a public IP or a DNS name whose whole answer
	holds public addresses only. The delivery checks the answer again when it connects.
	"""
	if not isinstance(url, str) or not url or len(url) > MAX_URL_LENGTH:
		raise TargetRefusedError("The receiver address is not allowed")
	try:
		check_url(url)
		parsed = urlsplit(url)
		resolve_addresses(parsed.hostname, parsed.port or 443)
	except FetchError:
		raise TargetRefusedError("The receiver address is not allowed") from None
	return url


def new_secret() -> str:
	"""A signing secret in the Standard Webhooks format: `whsec_` and 32 random bytes in base64."""
	return SIGNING_KEY_PREFIX + base64.b64encode(secrets.token_bytes(SECRET_BYTES)).decode("ascii")


def secret_key(secret: str) -> bytes:
	return base64.b64decode(secret.removeprefix(SIGNING_KEY_PREFIX), validate=True)


def _required_name(raw: object, label: str) -> str:
	text = raw.strip() if isinstance(raw, str) else ""
	if not text or len(text) > MAX_NAME_LENGTH:
		raise SubscriptionFieldError(f"A {label} of at most {MAX_NAME_LENGTH} characters is required")
	return text


@dataclass(frozen=True)
class StoredSubscription:
	"""One stored receiver. The secret belongs to this receiver only."""

	name: str
	event: str
	company: str
	url: str
	secret: str = field(repr=False)
	enabled: bool = True


@dataclass(frozen=True)
class UndeliveredEvent:
	"""A notification that was not delivered after its tries. `last_status` is 0 without an answer."""

	name: str
	subscription: str
	event: str
	company: str
	delivery_id: str
	body: str
	attempts: int
	last_status: int
	status: str


class FrappeEventStore:
	"""Reads and writes the subscription records of the open site. Callers check permissions first."""

	def add_subscription(self, event: str, company: str, url: str, secret: str) -> str:
		import frappe

		doc = frappe.get_doc(
			{
				"doctype": SUBSCRIPTION_DOCTYPE,
				"event_name": event,
				"company": company,
				"url": url,
				"signing_secret": secret,
				"enabled": 1,
			}
		)
		# ignore-permissions: only the create_event_subscription endpoint calls this after its admin role check. The DocType has no create right.
		doc.insert(ignore_permissions=True)
		return doc.name

	def subscription(self, name: str) -> StoredSubscription | None:
		import frappe
		from frappe.utils.password import get_decrypted_password

		row = frappe.db.get_value(
			SUBSCRIPTION_DOCTYPE, name, ["name", "event_name", "company", "url", "enabled"], as_dict=True
		)
		if not row:
			return None
		secret = get_decrypted_password(SUBSCRIPTION_DOCTYPE, name, "signing_secret", raise_exception=False)
		return StoredSubscription(
			row.name, row.event_name, row.company, row.url, secret or "", bool(row.enabled) and bool(secret)
		)

	def matching_subscriptions(self, event: str, company: str) -> list[StoredSubscription]:
		import frappe

		# list-limit: every receiver of the event must get the notification. The table is a small setting.
		names = frappe.get_all(
			SUBSCRIPTION_DOCTYPE,
			filters={"event_name": event, "company": company, "enabled": 1},
			pluck="name",
			order_by="creation asc",
		)
		found = (self.subscription(name) for name in names)
		return [subscription for subscription in found if subscription and subscription.enabled]

	def add_undelivered(self, record: dict) -> str:
		import frappe

		doc = frappe.get_doc({"doctype": UNDELIVERED_DOCTYPE, **record})
		# ignore-permissions: server-side delivery job only, never an endpoint. The DocType has no create right.
		doc.insert(ignore_permissions=True)
		return doc.name

	def undelivered_event(self, name: str) -> UndeliveredEvent | None:
		import frappe

		fields = list(UndeliveredEvent.__dataclass_fields__)
		row = frappe.db.get_value(UNDELIVERED_DOCTYPE, name, fields, as_dict=True)
		if not row:
			return None
		return UndeliveredEvent(**{key: row.get(key) for key in fields})

	def claim_undelivered(self, name: str, now: datetime.datetime) -> bool | None:
		"""Move a record to `Queued` under a row lock. None when the record does not exist.

		A `Pending` record is claimed. A `Queued` record is claimed again only when its job is lost.
		"""
		import frappe

		row = frappe.db.get_value(
			UNDELIVERED_DOCTYPE, name, ["status", "queued_at"], as_dict=True, for_update=True
		)
		if not row:
			return None
		if not may_claim(row.status, row.queued_at, now):
			return False
		frappe.db.set_value(UNDELIVERED_DOCTYPE, name, {"status": QUEUED, "queued_at": now})
		return True

	def finish_undelivered(self, name: str, status: str, last_status: int, attempts: int) -> None:
		import frappe

		frappe.db.set_value(
			UNDELIVERED_DOCTYPE,
			name,
			{"status": status, "last_status": last_status, "attempts": attempts},
		)


def may_claim(status: str, queued_at: datetime.datetime | None, now: datetime.datetime) -> bool:
	"""A `Pending` record, or a `Queued` record whose job did not finish within the timeout."""
	if status == PENDING:
		return True
	return status == QUEUED and (queued_at is None or now - queued_at >= REDELIVERY_CLAIM_TIMEOUT)


def _site_now() -> datetime.datetime:
	from frappe.utils import now_datetime

	return now_datetime()


def _site_queue(method: str, **kwargs):
	from platform_core.sdk.jobs import SiteJobs

	# The job starts only after the request commits, so it always finds the stored records.
	return SiteJobs().enqueue(method, enqueue_after_commit=True, **kwargs)


class EventDelivery:
	"""Stored subscriptions, background delivery and manual redelivery for one site."""

	def __init__(
		self, store, *, queue=_site_queue, request=None, sender_factory=WebhookSender, clock=_site_now
	):
		self._store = store
		self._queue = queue
		self._request = request
		self._sender_factory = sender_factory
		self._clock = clock

	def subscribe(self, event: object, company: object, url: object) -> dict:
		"""Store a subscription and return it with its signing secret. The secret is shown only here."""
		event = _required_name(event, "event name")
		company = _required_name(company, "company")
		url = check_target(url)
		secret = new_secret()
		name = self._store.add_subscription(event, company, url, secret)
		return {"name": name, "event": event, "company": company, "url": url, "secret": secret}

	def publish(self, event: str, company: str, body: bytes | EventPayload) -> list[str]:
		"""Queue one delivery for each matching subscription and return the delivery ids."""
		event = _required_name(event, "event name")
		company = _required_name(company, "company")
		if isinstance(body, EventPayload):
			if body.event != event:
				raise ValueError("The payload event must match the published event name")
			_check_active_site_tenant(body.tenant)
			body = body.to_bytes(choose_locale(None, _active_tenant_language()))
		if not isinstance(body, bytes) or not body:
			raise ValueError("Expected a non-empty JSON body as bytes")
		text = body.decode("utf-8")
		delivery_ids = []
		for subscription in self._store.matching_subscriptions(event, company):
			delivery_id = str(uuid4())
			self._queue(
				DELIVERY_JOB, subscription=subscription.name, delivery_id=delivery_id, body=text, attempt=1
			)
			delivery_ids.append(delivery_id)
		return delivery_ids

	def run_delivery(self, subscription: str, delivery_id: str, body: str, attempt: int = 1) -> str:
		"""Make one try. Queue the next try, or store the notification after the last try."""
		target = self._store.subscription(subscription)
		if target is None or not target.enabled:
			return "dropped"
		status = self._try(target, delivery_id, body)
		if 200 <= status < 300:
			return "delivered"
		if attempt < MAX_ATTEMPTS:
			self._queue(
				DELIVERY_JOB,
				subscription=subscription,
				delivery_id=delivery_id,
				body=body,
				attempt=attempt + 1,
			)
			return "retrying"
		self._store.add_undelivered(
			{
				"subscription": target.name,
				"event": target.event,
				"company": target.company,
				"delivery_id": delivery_id,
				"body": body,
				"attempts": attempt,
				"last_status": status,
				"status": PENDING,
			}
		)
		return "stored"

	def redeliver(self, name: object) -> dict:
		"""Queue one new try for a stored notification. A second call before it finishes is refused."""
		if not isinstance(name, str) or not name:
			raise UndeliveredNotFoundError(name)
		claimed = self._store.claim_undelivered(name, self._clock())
		if claimed is None:
			raise UndeliveredNotFoundError(name)
		if not claimed:
			raise AlreadyQueuedError(name)
		self._queue(REDELIVERY_JOB, undelivered=name)
		return {"name": name, "status": QUEUED}

	def run_redelivery(self, undelivered: str) -> str:
		"""Send the stored body once with its original delivery id."""
		record = self._store.undelivered_event(undelivered)
		if record is None or record.status != QUEUED:
			return "skipped"
		status = 0
		try:
			target = self._store.subscription(record.subscription)
			if target and target.enabled:
				status = self._try(target, record.delivery_id, record.body)
		finally:
			# An error in this job still frees the record, so it can be redelivered again.
			done = 200 <= status < 300
			self._store.finish_undelivered(
				undelivered, REDELIVERED if done else PENDING, status, int(record.attempts or 0) + 1
			)
		return "delivered" if done else "pending"

	def _try(self, target: StoredSubscription, delivery_id: str, body: str) -> int:
		sender = self._sender_factory(secret_key(target.secret), request=self._request)
		return sender.deliver_once(target.url, body.encode("utf-8"), delivery_id)


def for_current_site() -> EventDelivery:
	"""The delivery service of the open site, backed by its database and its job queue."""
	return EventDelivery(FrappeEventStore())


def publish_event(event: str, company: str, body: bytes | EventPayload) -> list[str]:
	"""Queue the event for every stored subscription of the event and company. See `EventDelivery`."""
	return for_current_site().publish(event, company, body)


def verify_webhook_delivery(
	secret: str | bytes,
	headers: Mapping[str, str],
	raw_body: bytes,
	consumer: EventConsumerContract,
	*,
	active_tenant: str,
) -> dict[str, object]:
	"""Verify Standard Webhooks HMAC-SHA256 headers and validate the event against `consumer`."""
	if not isinstance(secret, (str, bytes)):
		raise EventPermissionError("Invalid webhook signing secret.")
	try:
		raw_key = secret if isinstance(secret, bytes) else secret_key(secret)
	except (TypeError, ValueError) as key_err:
		raise EventPermissionError("Invalid webhook signing secret.") from key_err
	if len(raw_key) < 32:
		raise EventPermissionError("Invalid webhook signing secret.")
	delivery_id = headers.get("webhook-id", "") if isinstance(headers, Mapping) else ""
	timestamp = headers.get("webhook-timestamp", "") if isinstance(headers, Mapping) else ""
	signature_header = headers.get("webhook-signature", "") if isinstance(headers, Mapping) else ""
	if not all(isinstance(header, str) and header.isascii() for header in (delivery_id, timestamp, signature_header)):
		raise EventPermissionError("Invalid webhook headers.")
	if not timestamp.isdigit() or len(timestamp) > 12 or abs(int(time.time()) - int(timestamp)) > 300:
		raise EventPermissionError("Invalid or expired webhook timestamp.")
	scheme, separator, encoded_sig = signature_header.partition(",")
	if not (delivery_id and timestamp and separator and scheme == "v1" and isinstance(raw_body, bytes) and raw_body):
		raise EventPermissionError("Missing Standard Webhooks signature headers.")
	signed_message = f"{delivery_id}.{timestamp}.".encode("ascii") + raw_body
	expected_sig = base64.b64encode(hmac.digest(raw_key, signed_message, "sha256")).decode("ascii")
	if not hmac.compare_digest(expected_sig, encoded_sig):
		raise EventPermissionError("Webhook signature verification failed.")
	try:
		decoded = json.loads(raw_body.decode("utf-8"))
	except (UnicodeDecodeError, json.JSONDecodeError) as parse_err:
		raise InvalidEventEnvelopeError("Webhook body is not valid UTF-8 JSON.") from parse_err
	return consumer.read_envelope(decoded, active_tenant=active_tenant)


def run_delivery(subscription: str, delivery_id: str, body: str, attempt: int = 1) -> str:
	"""The queued delivery job. The worker calls it through `platform_core.sdk.jobs.run_site_job`."""
	return for_current_site().run_delivery(subscription, delivery_id, body, attempt)


def run_redelivery(undelivered: str) -> str:
	"""The queued manual redelivery job."""
	return for_current_site().run_redelivery(undelivered)
