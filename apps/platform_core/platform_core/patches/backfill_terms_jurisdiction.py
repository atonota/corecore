# SPDX-License-Identifier: MIT
"""CC-P294: give terms versions and acceptances from before CC-P294 the company country."""

from platform_core.identity.terms_acceptance import backfill_jurisdiction


def execute():
	return backfill_jurisdiction()
