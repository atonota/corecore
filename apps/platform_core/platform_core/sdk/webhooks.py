# SPDX-License-Identifier: MIT
"""Signed JSON deliveries for site modules using the Standard Webhooks wire format."""

import base64
import hmac
import json
import re
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from uuid import uuid4

from platform_core.net.safe_fetch import FetchError
from platform_core.notification_email import choose_locale

_MACHINE_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")


def _record_for_review(delivery_id: str, status: int | None):
	import frappe

	frappe.log_error(
		title="Bildirim teslimini inceleyin",
		message=f"Teslim kimliği: {delivery_id}\n3 denemede teslim edilemedi. HTTP: {status or 'Cevap yok'}",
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


@dataclass(frozen=True, slots=True)
class EventPayload:
	"""Structured webhook event whose machine codes remain in English across locales."""

	event: str
	status: str = ""
	code: str = ""
	details: Mapping[str, object] = field(default_factory=dict)
	message: str = ""
	context: str | None = None

	def __post_init__(self) -> None:
		_require_machine_code(self.event, "event")
		if self.status:
			_require_machine_code(self.status, "status")
		if self.code:
			_require_machine_code(self.code, "code")
		if not isinstance(self.details, Mapping):
			raise ValueError("Expected a mapping for event details")

	def to_bytes(self, locale: str, *, translate=None) -> bytes:
		"""Serialize the JSON event body without translating machine codes."""
		envelope: dict[str, object] = {"type": self.event}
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
		if isinstance(body, EventPayload) and body.event != event:
			raise ValueError("The payload event must match the published event name")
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
