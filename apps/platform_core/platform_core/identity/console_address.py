# SPDX-License-Identifier: MIT
"""Address of the panel's identity section and the sign-in scope it needs (decisions 0046 and 0047).

Sign-in reads only this file. The section's operations (organizations, applications, usage) live in
`console.py`. That is idpass's commercial use, and sign-in must not depend on it.
`dev/module-boundaries.json` (`separated_imports`) enforces the split.

- Site setting `identity_console_url`: HTTPS address of the service. Empty means the section is closed.
"""

from urllib.parse import urlsplit

import frappe

from platform_core.identity import site_settings

URL_KEY = "identity_console_url"
# Optional client scope of the site's sign-in client. It adds only the section's audience.
SCOPE = "aud-identity-console"


def service_url() -> str | None:
	"""The checked root address of the service, or None. A broken value closes the section."""
	root_url = frappe.conf.get(URL_KEY)
	if not isinstance(root_url, str) or any(ord(char) <= 32 or ord(char) == 127 for char in root_url):
		return None
	try:
		address = urlsplit(root_url)
		_port = address.port
	except ValueError:
		return None
	if (
		address.scheme != "https"
		or not address.hostname
		or address.username is not None
		or address.query
		or address.fragment
		or address.path not in ("", "/")
	):
		return None
	return root_url.rstrip("/")


def sign_in_scopes() -> tuple[str, ...]:
	"""Extra sign-in scope. Only a site with the section asks for it: the realm must know the scope first."""
	return (SCOPE,) if service_url() and not site_settings.other_issuer() else ()
