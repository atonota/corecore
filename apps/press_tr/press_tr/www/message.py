# SPDX-License-Identifier: AGPL-3.0
"""Message page of the Press host. A guest without access sees the product 403 page (AJA-5457)."""

from press_tr.status_pages import fill_message

no_cache = 1


def get_context(context):
	fill_message(context)
