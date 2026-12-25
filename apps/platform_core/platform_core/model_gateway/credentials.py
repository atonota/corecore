# SPDX-License-Identifier: MIT
"""Secret references of model connections (CC-144).

Every company has its own Frappe site. A connection is resolved on the current
site, and the gateway receives only a reference to its key. The key is read at
send time, and only when the reference belongs to the site of the request.
"""

from dataclasses import dataclass

import frappe
from frappe.utils.password import get_decrypted_password

from platform_core.model_gateway import adapters

DOCTYPE = "PLT AI API"
FIELD = "api_key"


def current_site():
	"""Return the site of the running request or job, or an empty string."""
	site = getattr(frappe.local, "site", None)
	return site if isinstance(site, str) else ""


@dataclass(frozen=True)
class SecretRef:
	"""Names the encrypted key of one connection on one site. It holds no secret."""

	site: str
	api: str

	def reveal(self):
		"""Read the key. A reference from another site never reads a key."""
		if not self.site or not self.api or current_site() != self.site:
			raise adapters.GatewayError("configuration", may_be_billed=False)
		return get_decrypted_password(DOCTYPE, self.api, FIELD, raise_exception=False) or ""


def for_connection(api):
	"""Return the key reference of a connection on the current site."""
	if api.auth_type == "none":
		return ""
	return SecretRef(current_site(), api.name)
