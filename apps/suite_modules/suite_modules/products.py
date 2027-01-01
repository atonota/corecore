# SPDX-License-Identifier: AGPL-3.0
"""The Suite products as separate modules. This file holds data and pure rules, no Frappe call.

Suite is one Frappe app. The core opens and closes whole apps, so this table splits Suite into
products. Suite's own code is never changed: a product is known by its addresses and package names.
"""

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Product:
	id: str
	title: str
	path: str
	"""The page the panel opens."""
	owners: tuple[str, ...]
	"""Names of the product in `/api/suite/<owner>/` and in `suite.<owner>.` method names."""
	pages: tuple[str, ...]
	needs: tuple[str, ...] = ()
	"""Products that must be open too. Documents are Drive files, so they need Drive."""


PRODUCTS = (
	Product("mail", "Mail", "/mail", ("mail",), ("mail", "contacts")),
	Product("calendar", "Calendar", "/calendar", ("calendar",), ("calendar", "book"), ("mail",)),
	Product("drive", "Drive", "/drive", ("drive",), ("drive", "l", "dav")),
	Product("writer", "Writer", "/writer", ("writer",), ("writer",), ("drive",)),
	Product("sheets", "Sheets", "/sheets", ("sheets",), ("sheets",), ("drive",)),
	Product("slides", "Slides", "/slides", ("slides",), ("slides",), ("drive",)),
	Product("draw", "Draw", "/drive/recent?type=drawing", ("draw",), ("draw",), ("drive",)),
	Product("meet", "Meet", "/meet", ("meet",), ("meet",)),
)
BY_ID = {product.id: product for product in PRODUCTS}
METHOD_PREFIXES = ("/api/method/", "/api/v1/method/", "/api/v2/method/")
# The core guards and counts its own sign-in methods. This list names only what Suite adds.
SIGN_IN_METHODS = (
	"suite.api.routes.security_",
	"suite.api.security.security_",
	"suite.suite_core.security.",
	"suite.composition.access.login_via_key",
	"suite.composition.access.send_login_link",
)
SIGN_IN_PATHS = ("/api/suite/security/",)
SIGN_IN_READS = ("/api/suite/security/status",)
"""Reading the status is harmless. The Suite pages ask for it."""


def closed_with_dependants(configured: Iterable[object]) -> frozenset[str]:
	"""Return the closed products and every product that cannot work without one of them."""
	closed = {product_id for product_id in configured if isinstance(product_id, str) and product_id in BY_ID}
	while True:
		added = {p.id for p in PRODUCTS if p.id not in closed and closed.intersection(p.needs)}
		if not added:
			return frozenset(closed)
		closed |= added


def product_of(path: str, methods: Iterable[object] = ()) -> str | None:
	"""Return the product that owns a request path or one of the called methods."""
	names = [name for name in methods if isinstance(name, str)]
	names += [path[len(prefix) :] for prefix in METHOD_PREFIXES if path.startswith(prefix)]
	for name in names:
		parts = name.strip("/").split(".")
		if len(parts) > 1 and parts[0] == "suite":
			for product in PRODUCTS:
				if parts[1] in product.owners:
					return product.id
	parts = [part for part in path.split("/") if part]
	if parts[:2] == ["api", "suite"]:
		owner = parts[2] if len(parts) > 2 else ""
		return next((p.id for p in PRODUCTS if owner in p.owners), None)
	page = parts[0] if parts else ""
	return next((p.id for p in PRODUCTS if page in p.pages), None)


def is_suite_sign_in(path: str, methods: Iterable[object] = ()) -> bool:
	"""True for Suite's own sign-in and second factor. With the gate on, the central sign-in owns both."""
	names = [name for name in methods if isinstance(name, str)]
	names += [path[len(prefix) :] for prefix in METHOD_PREFIXES if path.startswith(prefix)]
	if path.rstrip("/") in SIGN_IN_READS or any(name.endswith(".security_status_get") for name in names):
		return False
	return path.startswith(SIGN_IN_PATHS) or any(name.startswith(SIGN_IN_METHODS) for name in names)


def is_file_sync(path: str) -> bool:
	"""True for the WebDAV address. It reads a user name and a password on every request."""
	return path == "/dav" or path.startswith("/dav/")


SUITE_PAGES = {"suite", "home", "d", "people", "admin", "notifications", "join"}


def is_suite_page(path: str) -> bool:
	"""True for an address that opens a Suite screen."""
	page = path.strip("/").split("/", 1)[0]
	return page in SUITE_PAGES or any(page in p.pages for p in PRODUCTS)
