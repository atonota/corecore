# SPDX-License-Identifier: MIT
"""G-173: warn the caller of a deprecated stable endpoint at run time.

`contracts/api-stability.json` holds the deprecation notices. `deprecations.json` next to this
file is the runtime copy. `dev/api_ownership/stability_check.py` keeps the two equal.

A call to a deprecated endpoint gets two headers:

- `Deprecation: @<unix time>` (RFC 9745) tells when the endpoint was deprecated.
- `X-API-Deprecation: since=<version>; removal=<version>; replacement=<endpoint>`.

The site log gets one warning line. The line names only the endpoint and the versions.
"""

import json
import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

import frappe

DEPRECATIONS_FILE = Path(__file__).with_name("deprecations.json")
METHOD_PATH = re.compile(r"/api/(?:v[12]/)?method/(?P<name>[A-Za-z0-9_.]+)/?")


@lru_cache(maxsize=1)
def load_deprecations() -> dict:
	return json.loads(DEPRECATIONS_FILE.read_text(encoding="utf-8"))


def called_method(request) -> str | None:
	"""Return the whitelisted method name of this request, or None."""
	form_dict = getattr(frappe.local, "form_dict", None) or {}
	command = form_dict.get("cmd")
	if isinstance(command, str) and command:
		return command
	match = METHOD_PATH.fullmatch(getattr(request, "path", "") or "")
	return match["name"] if match else None


def deprecation_value(date: str) -> str:
	day = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
	return f"@{int(day.timestamp())}"


def add_deprecation_headers(response, request=None, deprecations: dict | None = None) -> None:
	"""Add the deprecation headers when the request called a deprecated endpoint."""
	if response is None:
		return
	notices = load_deprecations() if deprecations is None else deprecations
	if not notices:
		return
	name = called_method(request)
	notice = notices.get(name) if name else None
	if not notice:
		return
	details = f"since={notice['since']}; removal={notice['removal']}"
	if notice.get("replacement"):
		details += f"; replacement={notice['replacement']}"
	response.headers["Deprecation"] = deprecation_value(notice["date"])
	response.headers["X-API-Deprecation"] = details
	frappe.logger("api_deprecation").warning(f"Deprecated API called: {name}; {details}")
