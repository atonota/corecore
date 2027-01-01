# SPDX-License-Identifier: MIT
"""Tax for modules through the `tax` locale provider kind (CC-P421).

A module sends the lines of its document and gets the tax breakdown back:

```python
from platform_core.sdk import tax

breakdown = tax.calculate_tax(
	[{"line_id": "1", "description": "Item", "net": "100.00", "tax_class": "standard"}],
	billing_country="TR", currency="TRY",
)
```

Rules:

- The provider is chosen by `locale_providers` from the site's `tenant_data_region`. Without a
  provider for the region `ProviderNotFoundError` is raised. No other provider is chosen silently.
- The result follows the TaxResult schema in contracts/tax_result.openapi.json. Amounts are
  decimal text and are worked out with Decimal.
- The SDK holds no tax rate. The provider owns the rules.
- When a rule is unknown the line is "not calculated" and its tax is null. A zero is never written
  in place of an unknown tax. A provider answer that reports a total over an unknown line is
  refused with `TaxResultError`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from platform_core.sdk import locale_providers
from platform_core.sdk.locale_providers import ProviderNotFoundError

__all__ = ["ProviderNotFoundError", "TaxResultError", "calculate_tax", "check_result"]

KIND = locale_providers.TaxProvider.kind


class TaxResultError(ValueError):
	"""The provider answered a total although a line tax is unknown."""


def check_result(breakdown: Mapping) -> Mapping:
	"""Refuse a tax result whose totals hide an unknown line tax."""
	unknown = any(line.get("tax") is None for line in breakdown["lines"])
	totals = breakdown["totals"]
	if unknown and (totals.get("tax") is not None or totals.get("gross") is not None):
		raise TaxResultError("A tax total was reported although a line tax is unknown.")
	return breakdown


def calculate_tax(
	lines: Sequence[Mapping],
	*,
	billing_country: str,
	currency: str,
	discount: str = "0",
	buyer_tax_id: str | None = None,
) -> dict:
	"""The tax of every line and the totals from the tax provider of this site's region."""
	provider = locale_providers.provider_for(KIND)
	breakdown = provider.calculate(
		[dict(line) for line in lines],
		billing_country=billing_country,
		currency=currency,
		discount=discount,
		buyer_tax_id=buyer_tax_id,
	)
	return dict(check_result(breakdown))
