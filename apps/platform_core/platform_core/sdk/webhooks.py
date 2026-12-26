# SPDX-License-Identifier: MIT
"""Signed JSON deliveries for site modules using the Standard Webhooks wire format."""

import base64
import hmac
import time
from dataclasses import dataclass, field
from uuid import uuid4

from platform_core.net.safe_fetch import FetchError


def _record_for_review(delivery_id: str, status: int | None):
	import frappe

	frappe.log_error(
		title=frappe._("Review the webhook delivery", context="platform_core.sdk"),
		message=f"Delivery ID: {delivery_id}\nNot delivered after 3 attempts. HTTP: {status or 'no response'}",
	)


class WebhookSender:
	"""Use a separate raw signing key for each site's receiving endpoint."""

	def __init__(self, key: bytes, *, request=None, wait=time.sleep, review=_record_for_review):
		if not isinstance(key, bytes) or len(key) < 32:
			raise ValueError("A signing key of at least 32 bytes is required")
		if request is None:
			from platform_core.net.safe_fetch import request

		self._key = key
		self._request = request
		self._wait = wait
		self._review = review

	def send(self, url: str, body: bytes):
		"""Sign the exact JSON bytes sent over HTTPS and return the transport response."""
		if not isinstance(body, bytes) or not body:
			raise ValueError("Expected a non-empty JSON body as bytes")
		delivery_id = str(uuid4())
		backoff = (1, 2)
		for attempt in range(len(backoff) + 1):
			if attempt:
				self._wait(backoff[attempt - 1])
			try:
				response = self._attempt(url, body, delivery_id)
			except FetchError:
				if attempt == len(backoff):
					self._review(delivery_id, None)
					raise
				continue
			if 200 <= response.status_code < 300:
				return response
		self._review(delivery_id, response.status_code)
		return response

	def _attempt(self, url: str, body: bytes, delivery_id: str):
		timestamp = str(int(time.time()))
		message = f"{delivery_id}.{timestamp}.".encode("ascii") + body
		signature = base64.b64encode(hmac.digest(self._key, message, "sha256")).decode("ascii")
		return self._request(
			"POST",
			url,
			body=body,
			headers={
				"Content-Type": "application/json",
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


class EventPublisher:
	"""Deliver an event only to the subscriptions of the same event name and the same company."""

	def __init__(self, subscriptions, *, request=None, sender_factory=WebhookSender):
		self._subscriptions = tuple(subscriptions)
		self._request = request
		self._sender_factory = sender_factory

	def matching(self, event: str, company: str) -> list[EventSubscription]:
		"""Look up the event name and the company together. Both must match exactly."""
		if not isinstance(event, str) or not event:
			raise ValueError("An event name is required")
		if not isinstance(company, str) or not company:
			raise ValueError("A company is required")
		return [s for s in self._subscriptions if s.event == event and s.company == company]

	def publish(self, event: str, company: str, body: bytes) -> list:
		"""Send one signed delivery to each matching receiver and return the transport responses."""
		return [
			self._sender_factory(s.key, request=self._request).send(s.url, body)
			for s in self.matching(event, company)
		]
