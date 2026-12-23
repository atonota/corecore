# SPDX-License-Identifier: AGPL-3.0
"""Error page of the Press host for errors that a request hook raised (white label, AJA-5457)."""

from press_tr.status_pages import fill

no_cache = 1


def get_context(context):
	fill(context, int(context.http_status_code or 500))
