# SPDX-License-Identifier: MIT
"""CC-P196: read the edge request id and build the header for calls to other services.

These helpers read only `frappe.local`. They live in the shell module so that identity code can
add the header without depending on observability. `platform_core.observability.request_id`
keeps the same names for its other callers.
"""

import re

import frappe

HEADER = "X-Request-Id"
MAX_LENGTH = 128
_FORMAT = re.compile(rf"[A-Za-z0-9-]{{1,{MAX_LENGTH}}}")
LOCAL_KEY = "edge_request_id"


def valid_request_id(header_value: object) -> str | None:
	"""Return the value when it has only letters, digits and hyphens. Otherwise return None."""
	if isinstance(header_value, str) and _FORMAT.fullmatch(header_value):
		return header_value
	return None


def current_request_id() -> str | None:
	"""The id of the request this code runs in, or None outside a request."""
	local = getattr(frappe, "local", None)
	return valid_request_id(getattr(local, LOCAL_KEY, None))


def outbound_headers() -> dict[str, str]:
	"""The header for a call to another service. Empty when this request has no id."""
	request_id = current_request_id()
	return {HEADER: request_id} if request_id else {}
