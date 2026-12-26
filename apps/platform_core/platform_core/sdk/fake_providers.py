# SPDX-License-Identifier: MIT
"""Sample providers for every locale provider kind (CC-P274).

They stand in for real services in tests and on trial sites. They never call the network and
never hold a secret. Each provider records its calls in `calls` and answers with a fixed receipt.
No app registers them in production. A trial site lists them in its own app's
`locale_providers` hook.
"""

from __future__ import annotations

from platform_core.sdk import locale_providers as base


class _Recorder:
	def __init__(self, entry, region):
		super().__init__(entry, region)
		self.calls: list[tuple] = []

	def _record(self, action: str, *args) -> dict:
		self.calls.append((action, *args))
		return {
			"provider": self.name,
			"region": self.region,
			"status": "accepted",
			"reference": f"sample-{self.name}-{len(self.calls)}",
		}


class FakeESignature(_Recorder, base.ESignatureProvider):
	def sign(self, document: bytes, signer: str) -> dict:
		return self._record("sign", len(document), signer)


class FakeShipping(_Recorder, base.ShippingProvider):
	def create_shipment(self, reference: str, address: str) -> dict:
		return self._record("create_shipment", reference, address)


class FakeAccounting(_Recorder, base.AccountingProvider):
	def post_entry(self, entry: dict) -> dict:
		return self._record("post_entry", dict(entry))


class FakeMessaging(_Recorder, base.MessagingProvider):
	@property
	def sent(self) -> list[tuple[str, str]]:
		return [(recipient, text) for action, recipient, text in self.calls if action == "send"]

	def send(self, recipient: str, text: str) -> dict:
		return self._record("send", recipient, text)


class FakeNationalIdentity(_Recorder, base.NationalIdentityProvider):
	def verify(self, identifier: str, full_name: str) -> dict:
		return self._record("verify", identifier, full_name)


class FakeMaps(_Recorder, base.MapsProvider):
	def geocode(self, address: str) -> dict:
		return {**self._record("geocode", address), "latitude": 0.0, "longitude": 0.0}
