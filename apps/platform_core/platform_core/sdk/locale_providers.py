# SPDX-License-Identifier: MIT
"""Country-specific service providers chosen by the company's data region (CC-P274).

Some services differ by country: e-signature, shipping, accounting, messaging, national identity,
maps, payment (CC-P419), tax (CC-P421) and e-invoice (CC-P420). An app registers each provider in its `hooks.py` under `locale_providers`:

```python
locale_providers = [
	{"kind": "messaging", "name": "acme_tr_sms", "regions": ["TR"], "provider": "acme.sms.TrSms"},
	{"kind": "messaging", "name": "acme_any_sms", "regions": [], "provider": "acme.sms.AnySms",
		"fallback": True},
]
```

The site's own `tenant_data_region` setting names the company's data region, for example `"TR"`.
`provider_for(kind)` chooses the provider in this order:

1. The provider of that kind whose regions contain the site's region.
2. Otherwise the fallback provider of that kind, when one is registered.
3. Otherwise `ProviderNotFoundError`. The registry never moves to another provider silently.

Two providers of one kind may not claim the same region, and a kind has at most one fallback, so
the choice never depends on the order of the installed apps.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

HOOK = "locale_providers"
REGION_SETTING = "tenant_data_region"

_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
_REGION = re.compile(r"[A-Z]{2}")
_PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+")


class ProviderNotFoundError(LookupError):
	"""No provider of the kind serves the region and no fallback is registered."""

	def __init__(self, kind: str, region: str | None):
		where = f"region {region}" if region else "a site without a data region"
		super().__init__(f"No {kind} provider is registered for {where} and no fallback is defined.")
		self.kind = kind
		self.region = region


class LocaleProvider:
	"""Base of every provider. The registry passes the entry and the served region to the builder."""

	kind = ""

	def __init__(self, entry: ProviderEntry, region: str | None):
		self.entry = entry
		self.name = entry.name
		# The region this provider serves for the site, or None when it serves as the fallback.
		self.region = region


class ESignatureProvider(LocaleProvider):
	kind = "e_signature"

	def sign(self, document: bytes, signer: str) -> dict:
		raise NotImplementedError


class ShippingProvider(LocaleProvider):
	kind = "shipping"

	def create_shipment(self, reference: str, address: str) -> dict:
		raise NotImplementedError


class AccountingProvider(LocaleProvider):
	kind = "accounting"

	def post_entry(self, entry: dict) -> dict:
		raise NotImplementedError


class MessagingProvider(LocaleProvider):
	kind = "messaging"

	def send(self, recipient: str, text: str) -> dict:
		raise NotImplementedError


class NationalIdentityProvider(LocaleProvider):
	kind = "national_identity"

	def verify(self, identifier: str, full_name: str) -> dict:
		raise NotImplementedError


class MapsProvider(LocaleProvider):
	kind = "maps"

	def geocode(self, address: str) -> dict:
		raise NotImplementedError


class PaymentProvider(LocaleProvider):
	"""A payment service for modules (CC-P419). `platform_core.sdk.payments` is its only caller.

	The provider hosts the card form itself. The module and the SDK never receive card data: they
	get a `payment_url` to send the payer to. Every method answers a dict.

	- `start_payment` opens one payment for `idempotency_key`. A second call with the same key
	  answers the payment the first call opened and opens no other one. The answer holds
	  `payment_id`, `payment_url` (https) and `status`.
	- `payment_status` answers `payment_id` and `status`.
	- `refund` returns `amount` of the payment once for `idempotency_key` and answers `status`.
	"""

	kind = "payment"

	def start_payment(
		self,
		*,
		idempotency_key: str,
		amount: str,
		currency: str,
		reference: str,
		return_url: str,
		metadata: dict,
	) -> dict:
		raise NotImplementedError

	def payment_status(self, payment_id: str) -> dict:
		raise NotImplementedError

	def refund(self, payment_id: str, *, amount: str, currency: str, idempotency_key: str) -> dict:
		raise NotImplementedError


class TaxProvider(LocaleProvider):
	"""A tax service for modules (CC-P421). `platform_core.sdk.tax` is its only caller.

	The provider owns the tax rules; the SDK holds no rate. `rules` answers the rule table in the
	form `platform_core.tax_quote` reads, or None when the rule service cannot be reached.
	`calculate` answers a TaxResult (contracts/tax_result.openapi.json). A country without a rule
	is "not calculated": its tax is null, never zero.
	"""

	kind = "tax"

	def rules(self) -> dict | None:
		raise NotImplementedError

	def calculate(
		self,
		lines: list[dict],
		*,
		billing_country: str,
		currency: str,
		discount: str = "0",
		buyer_tax_id: str | None = None,
	) -> dict:
		from platform_core.tax_quote import quote

		return quote(
			lines,
			billing_country=billing_country,
			currency=currency,
			discount=discount,
			rules=self.rules(),
			buyer_tax_id=buyer_tax_id,
		)


class UnsupportedActionError(NotImplementedError):
	"""The provider does not offer this optional action in its country."""

	def __init__(self, provider: str, action: str):
		super().__init__(f"The e-invoice provider {provider} does not support {action}.")
		self.provider = provider
		self.action = action


class EInvoiceProvider(LocaleProvider):
	"""An e-invoice service for modules (CC-P420). A country plugs in its own subclass.

	- `send_invoice` issues one document for `invoice_key`. When the provider already holds a
	  document for the key, that document is answered with `replayed` set and none is made.
	- `invoice_status` answers `tracking_id` and `status`. `download_invoice` answers the issued
	  document as `content_type` and `content` bytes.
	- Cancel and return differ by country. `OPTIONAL_ACTIONS` lists the ones the provider offers.
	  A module asks `supports(action)` first. An action not offered raises `UnsupportedActionError`.
	"""

	kind = "e_invoice"
	ACTIONS = frozenset({"cancel", "return"})
	OPTIONAL_ACTIONS: frozenset[str] = frozenset()

	def supports(self, action: str) -> bool:
		if action not in self.ACTIONS:
			raise ValueError(f"Unknown e-invoice action: {action!r}.")
		return action in self.OPTIONAL_ACTIONS

	def send_invoice(self, *, invoice_key: str, document: dict) -> dict:
		if not isinstance(invoice_key, str) or not invoice_key.strip() or len(invoice_key) > 140:
			raise ValueError("invoice_key must be a text of 1 to 140 characters.")
		known = self.find_invoice(invoice_key)
		if known is not None:
			return {**known, "replayed": True}
		return {**self.issue_invoice(invoice_key=invoice_key, document=dict(document)), "replayed": False}

	def cancel_invoice(self, tracking_id: str, *, reason: str) -> dict:
		self._require("cancel")
		return self.cancel(tracking_id, reason=reason)

	def return_invoice(self, tracking_id: str, *, lines: list[dict]) -> dict:
		self._require("return")
		return self.issue_return(tracking_id, lines=lines)

	def _require(self, action: str) -> None:
		if not self.supports(action):
			raise UnsupportedActionError(self.name, action)

	def find_invoice(self, invoice_key: str) -> dict | None:
		raise NotImplementedError

	def issue_invoice(self, *, invoice_key: str, document: dict) -> dict:
		raise NotImplementedError

	def invoice_status(self, tracking_id: str) -> dict:
		raise NotImplementedError

	def download_invoice(self, tracking_id: str) -> dict:
		raise NotImplementedError

	def cancel(self, tracking_id: str, *, reason: str) -> dict:
		raise UnsupportedActionError(self.name, "cancel")

	def issue_return(self, tracking_id: str, *, lines: list[dict]) -> dict:
		raise UnsupportedActionError(self.name, "return")


BASES: dict[str, type[LocaleProvider]] = {
	base.kind: base
	for base in (
		ESignatureProvider,
		ShippingProvider,
		AccountingProvider,
		MessagingProvider,
		NationalIdentityProvider,
		MapsProvider,
		PaymentProvider,
		TaxProvider,
		EInvoiceProvider,
	)
}
KINDS = frozenset(BASES)


def normalize_region(code) -> str | None:
	"""A two-letter region code in upper case, or None when the value is not one."""
	if not isinstance(code, str):
		return None
	cleaned = code.strip().upper()
	return cleaned if _REGION.fullmatch(cleaned) else None


@dataclass(frozen=True, slots=True)
class ProviderEntry:
	kind: str
	name: str
	regions: frozenset[str]
	provider: str
	fallback: bool = False

	@classmethod
	def from_hook(cls, row) -> ProviderEntry:
		"""Check one `locale_providers` hook row. Anything unexpected is refused."""
		if not isinstance(row, dict):
			raise ValueError("A locale provider entry must be a dict.")
		kind, name, regions, provider = (row.get(key) for key in ("kind", "name", "regions", "provider"))
		fallback = row.get("fallback", False)
		if kind not in KINDS:
			raise ValueError(f"Unknown locale provider kind: {kind!r}.")
		if not isinstance(name, str) or not _NAME.fullmatch(name):
			raise ValueError(f"Invalid locale provider name: {name!r}.")
		if not isinstance(provider, str) or not _PATH.fullmatch(provider):
			raise ValueError(f"Invalid provider path for {name}.")
		if not isinstance(regions, (list, tuple)) or not isinstance(fallback, bool):
			raise ValueError(f"Invalid regions or fallback for {name}.")
		codes = [normalize_region(code) for code in regions]
		if None in codes or len(codes) != len(set(codes)):
			raise ValueError(f"Invalid region code for {name}.")
		if not codes and not fallback:
			raise ValueError(f"{name} serves no region and is not a fallback.")
		return cls(kind, name, frozenset(codes), provider, fallback)


class ProviderRegistry:
	"""Provider entries of one site. `loader` turns a class path into the class."""

	def __init__(self, loader: Callable[[str], object]):
		self._loader = loader
		self._entries: dict[tuple[str, str], ProviderEntry] = {}

	def register(self, entry: ProviderEntry) -> None:
		if (entry.kind, entry.name) in self._entries:
			raise ValueError(f"The {entry.kind} provider {entry.name} is registered twice.")
		for other in self._entries.values():
			if other.kind != entry.kind:
				continue
			shared = other.regions & entry.regions
			if shared:
				raise ValueError(f"Two {entry.kind} providers serve {', '.join(sorted(shared))}.")
			if other.fallback and entry.fallback:
				raise ValueError(f"The {entry.kind} kind has two fallback providers.")
		self._entries[(entry.kind, entry.name)] = entry

	def catalog(self) -> tuple[ProviderEntry, ...]:
		return tuple(self._entries[key] for key in sorted(self._entries))

	def select(self, kind: str, region: str | None) -> tuple[ProviderEntry, str | None]:
		"""The entry for the region and the region it serves. The fallback serves no region."""
		if kind not in KINDS:
			raise ValueError(f"Unknown locale provider kind: {kind!r}.")
		candidates = [entry for entry in self._entries.values() if entry.kind == kind]
		region = normalize_region(region)
		for entry in candidates:
			if region and region in entry.regions:
				return entry, region
		for entry in candidates:
			if entry.fallback:
				return entry, None
		raise ProviderNotFoundError(kind, region)

	def provider(self, kind: str, region: str | None) -> LocaleProvider:
		entry, served = self.select(kind, region)
		provider_class = self._loader(entry.provider)
		if not isinstance(provider_class, type) or not issubclass(provider_class, BASES[kind]):
			raise TypeError(f"{entry.provider} does not implement the {kind} provider interface.")
		return provider_class(entry, served)

	@classmethod
	def current(cls) -> ProviderRegistry:
		"""The entries that the apps installed on this site registered."""
		import frappe

		registry = cls(frappe.get_attr)
		for row in frappe.get_hooks(HOOK) or []:
			registry.register(ProviderEntry.from_hook(row))
		return registry


def site_region() -> str | None:
	"""The data region in this site's config, or None when it is missing or not a region code."""
	import frappe

	return normalize_region(frappe.conf.get("tenant_data_region"))


def provider_for(kind: str) -> LocaleProvider:
	"""The provider of `kind` for this site's data region. See the module text for the order."""
	return ProviderRegistry.current().provider(kind, site_region())
