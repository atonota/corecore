# SPDX-License-Identifier: MIT
"""Signed JSON deliveries for site modules using the Standard Webhooks wire format."""

import base64
import hmac
import time
from uuid import uuid4


class WebhookSender:
	"""Use a separate raw signing key for each site's receiving endpoint."""

	def __init__(self, key: bytes, *, request=None):
		if not isinstance(key, bytes) or len(key) < 32:
			raise ValueError("A signing key of at least 32 bytes is required")
		if request is None:
			from platform_core.net.safe_fetch import request

		self._key = key
		self._request = request

	def send(self, url: str, body: bytes):
		"""Sign the exact JSON bytes sent over HTTPS and return the transport response."""
		if not isinstance(body, bytes) or not body:
			raise ValueError("Expected a non-empty JSON body as bytes")
		delivery_id = str(uuid4())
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
