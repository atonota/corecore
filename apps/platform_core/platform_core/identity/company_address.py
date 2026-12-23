# SPDX-License-Identifier: MIT
"""A company address belongs to one application only (CC-69).

The company address is the subdomain of the future company site, for example `acme-yazilim`.
An application asks for an address before any site exists. The address is first
normalized, so "ACME Yazilim" and "acme_yazilim" are the same address.

The reservation is one database write in the request's transaction. The address is the primary
key of "PLT Company Address", so the database itself refuses a second row for it. When two
applications ask at the same moment, the second insert waits for the first one and then fails.

- The first application gets the address.
- The same application asking again gets the same answer. Nothing new is written.
- Another application gets 409 `CompanyAddressTaken`. The first reservation does not change.

No site is created here. Opening the site is the job of the site provider (press_tr).
"""

import re
import unicodedata
from typing import Protocol

import frappe
from frappe import _
from frappe.utils import now_datetime

from platform_core.identity.exceptions import CompanyAddressTaken, InvalidInput

DOCTYPE = "PLT Company Address"
MAX_APPLICATION = 140
MIN_ADDRESS, MAX_ADDRESS = 3, 63
# Raw input longer than this is refused before any work. A DNS name is at most 253 characters.
MAX_RAW_ADDRESS = 253
SAVEPOINT = "plt_company_address"
# Turkish capitals lower differently: "I" is the dotless i and "\u0130" is "i". Both become "i".
TURKISH_LETTERS = str.maketrans("çğ\u0131öşüÇĞIİÖŞÜ", "cgiosuCGIIOSU")
SEPARATORS = re.compile(r"[\s_\-]+")
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")
# Platform names. A company never gets one of these addresses.
RESERVED = frozenset(
	{"admin", "api", "app", "assets", "auth", "files", "login", "mail", "panel", "press", "static", "www"}
)


class AddressStore(Protocol):
	def insert(self, *, address: str, application: str) -> bool:
		"""Write the reservation. Return False when the address already has a row."""

	def owner(self, address: str) -> str | None:
		"""The application that holds the address, or None."""


class FrappeAddressStore:
	"""The "PLT Company Address" table of the current site."""

	def insert(self, *, address: str, application: str) -> bool:
		# A refused insert must not undo the other writes of the request, so it has its own savepoint.
		frappe.db.savepoint(SAVEPOINT)
		try:
			doc = frappe.get_doc(
				{
					"doctype": DOCTYPE,
					"address": address,
					"application": application,
					"reserved_at": now_datetime(),
				}
			)
			# ignore-permissions: the endpoint allows only the System Manager. The DocType has no create right.
			doc.insert(ignore_permissions=True, set_name=address)
		except frappe.DuplicateEntryError:
			frappe.db.rollback(save_point=SAVEPOINT)
			# Frappe adds "already exists" to the reply messages (model/document.py). The reply decides here.
			frappe.clear_last_message()
			return False
		return True

	def owner(self, address: str) -> str | None:
		return frappe.db.get_value(DOCTYPE, address, "application")


class CompanyAddresses:
	"""Reserve a normalized company address for exactly one application."""

	def __init__(self, store: AddressStore):
		self.store = store

	def reserve(self, *, application: object, address: object) -> dict:
		application = clean_application(application)
		address = normalize_address(address)
		if self.store.insert(address=address, application=application):
			return {"address": address, "application": application, "replayed": False}
		if self.store.owner(address) == application:
			return {"address": address, "application": application, "replayed": True}
		frappe.throw(
			_(
				"This company address is already reserved by another application.",
				context="platform_core.identity",
			),
			CompanyAddressTaken,
		)


def normalize_address(value: object) -> str:
	"""The subdomain form of an address: lowercase ASCII letters, digits and single hyphens.

	Example: " ACME  Yazilim " and "acme_yazilim" both become "acme-yazilim".
	A dot is refused: the address is one label, not a full host name.
	"""
	if not isinstance(value, str) or not value.strip():
		frappe.throw(
			_("Field {0} is required.", context="platform_core.identity").format("address"), InvalidInput
		)
	if len(value) > MAX_RAW_ADDRESS:
		frappe.throw(_("Company address is not valid.", context="platform_core.identity"), InvalidInput)
	text = unicodedata.normalize("NFKC", value).strip().translate(TURKISH_LETTERS)
	text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
	address = SEPARATORS.sub("-", text).strip("-")
	if not MIN_ADDRESS <= len(address) <= MAX_ADDRESS or not LABEL.fullmatch(address) or address in RESERVED:
		frappe.throw(_("Company address is not valid.", context="platform_core.identity"), InvalidInput)
	return address


def clean_application(value: object) -> str:
	if isinstance(value, str) and 0 < len(value.strip()) <= MAX_APPLICATION:
		return value.strip()
	frappe.throw(
		_("Field {0} is required.", context="platform_core.identity").format("application"), InvalidInput
	)
