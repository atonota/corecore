# SPDX-License-Identifier: MIT
"""Signed JSON deliveries for site modules using the Standard Webhooks wire format."""

import base64
import hmac
import time
from uuid import uuid4

from platform_core.net.safe_fetch import FetchError


def _record_for_review(delivery_id: str, status: int | None):
	import frappe

	frappe.log_error(
		title="Bildirim teslimini inceleyin",
		message=f"Teslim kimliği: {delivery_id}\n3 denemede teslim edilemedi. HTTP: {status or 'Cevap yok'}",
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
