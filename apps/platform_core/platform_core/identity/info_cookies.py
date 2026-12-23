# SPDX-License-Identifier: MIT
"""Keep the framework's info cookies inside the server (AJA-5430).

After sign-in the framework writes five readable info cookies next to "sid": the system user
flag, the full name, the user id, the user image and the user language. It expires the same five
on sign-out. The set is typical of the framework, so it tells a visitor what the site runs on,
and three of them carry personal data.

Nothing of ours reads them. The panel takes the user and the language from the bootstrap API and
the page language from the /panel HTML. Our sign-in page script reads no cookie. Only the
framework's own website script and Desk avatar fallback read them; those pages are for platform
operators, and without the cookies they show a generic avatar and no "switch to Desk" link.

The hook runs as an after_request hook. Frappe runs these hooks before it writes the cookie jar
into the response (frappe/app.py: run_after_request_hooks, then process_response and
flush_cookies), so the cookies are removed from the jar and never reach Set-Cookie. The session
cookie "sid" stays. The names are kept as SHA-256 hashes, as the white label rule asks.
"""

import hashlib

import frappe

INFO_COOKIE_HASHES = frozenset(
	{
		"d93deba951d962b523b505426e124f44b02b1208f0597b5084f66ae8e57c24a4",
		"4f5b8bde50bc8e1ccb8ccc54543bab4921826e598abb413fa00f188a80c56c4d",
		"f89d6b6960453241bc5b09b4d0d8ad86d53769e051473350c2bf94e39077967b",
		"922c8fa3bd2234a2e45645d3d9ef19cd8312ff28c6e4f95185e8c06d776ab065",
		"3f62a02e4d864992ab6da41cde176970412777c0dad5fa34abe5416f7b6206df",
	}
)


def is_info_cookie(name: str) -> bool:
	return hashlib.sha256(str(name).strip().lower().encode("utf-8")).hexdigest() in INFO_COOKIE_HASHES


def drop_info_cookies(response=None, request=None) -> None:
	"""Remove the info cookies from the pending cookie jar, expiring only those received."""
	cookie_jar = getattr(frappe.local, "cookie_manager", None)
	if cookie_jar is None:
		return
	for name in [name for name in cookie_jar.cookies if is_info_cookie(name)]:
		del cookie_jar.cookies[name]
	old_names = [name for name in (getattr(request, "cookies", None) or {}) if is_info_cookie(name)]
	cookie_jar.to_delete = [name for name in cookie_jar.to_delete if not is_info_cookie(name)] + old_names
