# SPDX-License-Identifier: AGPL-3.0
"""Missing page of the Press host: the product page, not the stock one (white label, AJA-5457)."""

from press_tr.status_pages import fill

no_cache = 1


def get_context(context):
	fill(context, 404)
